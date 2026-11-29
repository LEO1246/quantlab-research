"""Independently re-runnable synthetic receipt for the sealed-partition contract.

Builds a fresh temporary store per scenario and prints a JSON receipt. No real data.
Exit code 0 only when every scenario behaves as the contract requires.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from partition import PartitionError, SealedPartition


def make_store(root: Path, oos_sessions=("2025-07-07",)):
    (root / "is").mkdir(parents=True, exist_ok=True)
    (root / "oos").mkdir(parents=True, exist_ok=True)
    is_blob = b'{"sessions":["2025-01-06"]}'
    oos_blob = json.dumps({"sessions": list(oos_sessions)}).encode()
    (root / "is" / "panel.json").write_bytes(is_blob)
    (root / "oos" / "panel.json").write_bytes(oos_blob)
    manifest = {"ticket_id": "ticket-1",
                "is": {"first": "2025-01-01", "last": "2025-06-30",
                       "sha256": hashlib.sha256(is_blob).hexdigest()},
                "oos": {"first": "2025-07-01", "last": "2025-12-31",
                        "sha256": hashlib.sha256(oos_blob).hexdigest()}}
    path = root / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def scenario(name, expected, action):
    try:
        action()
        outcome = "ALLOWED"
    except PartitionError as exc:
        outcome = f"REJECTED:{exc}"
    return {"scenario": name, "expected": expected, "outcome": outcome,
            "pass": outcome.startswith(expected)}


def run():
    results = []
    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        root = Path(tmp)
        manifest = make_store(root)
        store = SealedPartition(root, manifest)
        store.authorise("ticket-1", "fp")
        results.append(scenario("normal evaluation", "EVALUATED",
                                lambda: store.evaluate_once("fp")))
        results[-1]["pass"] = results[-1]["outcome"].startswith("ALLOWED")

    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        root = Path(tmp)
        manifest = make_store(root)
        store = SealedPartition(root, manifest)
        store.authorise("ticket-1", "fp")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["oos"]["last"] = "2025-12-30"
        manifest.write_text(json.dumps(data), encoding="utf-8")
        results.append(scenario("manifest changed after issue", "REJECTED",
                                lambda: store.evaluate_once("fp")))

    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        root = Path(tmp)
        manifest = make_store(root, oos_sessions=())
        store = SealedPartition(root, manifest)
        store.authorise("ticket-1", "fp")
        results.append(scenario("empty OOS dates", "REJECTED",
                                lambda: store.evaluate_once("fp")))

    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        root = Path(tmp)
        manifest = make_store(root)
        store = SealedPartition(root, manifest)
        store.authorise("ticket-1", "fp")
        results.append(scenario("fingerprint mismatch", "REJECTED",
                                lambda: store.evaluate_once("other")))
        results.append(scenario("retry after failure", "REJECTED",
                                lambda: store.evaluate_once("fp")))

    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        root = Path(tmp)
        manifest = make_store(root)
        SealedPartition(root, manifest).authorise("ticket-1", "fp")
        child = (
            "import sys, json\n"
            "sys.path.insert(0, r'" + str(HERE) + "')\n"
            "from pathlib import Path\n"
            "from partition import PartitionError, SealedPartition\n"
            "try:\n"
            "    SealedPartition(Path(r'" + str(root) + "'), Path(r'" + str(manifest) + "')).evaluate_once('fp')\n"
            "    print('OK')\n"
            "except PartitionError:\n"
            "    print('REJECTED')\n")
        procs = [subprocess.Popen([sys.executable, "-B", "-c", child],
                                  stdout=subprocess.PIPE, text=True) for _ in range(2)]
        outcomes = [proc.communicate()[0].strip() for proc in procs]
        passed = outcomes.count("OK") == 1 and outcomes.count("REJECTED") == 1
        results.append({"scenario": "two concurrent evaluations", "expected": "exactly one wins",
                        "outcome": outcomes, "pass": passed})

    receipt = {"schema": "etf-evidence/partition-receipt/v1", "results": results,
               "all_pass": all(item["pass"] for item in results)}
    print(json.dumps(receipt, indent=2))
    return 0 if receipt["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(run())
