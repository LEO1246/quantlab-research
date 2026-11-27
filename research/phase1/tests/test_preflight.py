"""v8: path/digest preflight inside the structural boundary, exercised through the CLI."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORK = Path(__file__).resolve().parent.parent
DATES = ["2025-01-02", "2025-01-03", "2025-01-06"]
sys.path.insert(0, str(WORK))
import research_entry as app


def save(path: Path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


def base_config(folder: Path) -> dict:
    data = folder / "data.json"
    save(data, {"sessions": DATES, "rows": [
        {"symbol": s, "session": d, "open_milli": 1000, "close_milli": 1000}
        for d in DATES for s in ("A", "B")]})
    track = {"name": "t", "kind": "raw", "source": "synthetic",
             "snapshot_version": "v1", "available_at": "close"}
    return {"schema": app.SCHEMA_VERSION, "symbols": ["A", "B"], "mode": "atomic_skip",
            "initial_cash": "10000", "position_budget": "1000", "fee_rate": "0.0003",
            "default_direction_state": "assumed_open",
            "tracks": {"execution": track, "signal": dict(track)},
            "window": {"first": DATES[0], "last": DATES[-1]},
            "data": {"kind": "json", "path": str(data)},
            "expected": {"data_sha256": app.sha256_file(data)}, "events": []}


def run_cli(folder: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", str(WORK / "research_entry.py"),
                           "--config", str(folder / "config.json"),
                           "--out", str(folder / "out")],
                          capture_output=True, text=True)


class PreflightRejectionTests(unittest.TestCase):
    def _case(self, mutate):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            folder = Path(tmp)
            cfg = base_config(folder)
            mutate(cfg, folder)
            save(folder / "config.json", cfg)
            proc = run_cli(folder)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            receipt = json.loads((folder / "out" / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "rejected")
            self.assertEqual(receipt["error"]["type"], "ConfigError")
            self.assertFalse((folder / "out" / "ledger.json").exists())
            self.assertFalse((folder / "out" / "report.md").exists())

    def test_expected_null(self):
        self._case(lambda cfg, folder: cfg.update({"expected": None}))

    def test_expected_list(self):
        self._case(lambda cfg, folder: cfg.update({"expected": []}))

    def test_expected_integer(self):
        self._case(lambda cfg, folder: cfg.update({"expected": 123}))

    def test_path_null(self):
        self._case(lambda cfg, folder: cfg["data"].update({"path": None}))

    def test_path_integer(self):
        self._case(lambda cfg, folder: cfg["data"].update({"path": 123}))

    def test_path_empty(self):
        self._case(lambda cfg, folder: cfg["data"].update({"path": ""}))

    def test_digest_wrong_type(self):
        self._case(lambda cfg, folder: cfg["expected"].update({"data_sha256": 123}))

    def test_digest_not_hex(self):
        self._case(lambda cfg, folder: cfg["expected"].update({"data_sha256": "z" * 64}))

    def test_digest_missing(self):
        self._case(lambda cfg, folder: cfg["expected"].pop("data_sha256"))


class ConfigHashFailureTests(unittest.TestCase):
    def test_config_digest_read_failure_still_writes_a_receipt(self):
        from unittest import mock
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            folder = Path(tmp)
            save(folder / "config.json", base_config(folder))
            real = app.sha256_file

            def fake(path):
                if Path(path) == folder / "config.json":
                    raise PermissionError("denied by synthetic mock")
                return real(path)

            with mock.patch.object(app, "sha256_file", side_effect=fake):
                with self.assertRaises(app.ConfigError):
                    app.run(folder / "config.json", folder / "out")
            receipt = json.loads((folder / "out" / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "rejected")
            self.assertEqual(receipt["error"]["type"], "ConfigError")
            self.assertIsNone(receipt["config_sha256"])
            self.assertFalse((folder / "out" / "ledger.json").exists())
            self.assertFalse((folder / "out" / "report.md").exists())

    def test_optional_path_wrong_shape(self):
        def mutate(cfg, folder):
            cfg["data"]["sessions_file"] = 123
        PreflightRejectionTests._case(self, mutate)

    def test_boolean_digest(self):
        def mutate(cfg, folder):
            cfg["expected"]["data_sha256"] = True
        PreflightRejectionTests._case(self, mutate)

    def test_uppercase_digest_is_normalised(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            folder = Path(tmp)
            cfg = base_config(folder)
            cfg["expected"]["data_sha256"] = cfg["expected"]["data_sha256"].upper()
            save(folder / "config.json", cfg)
            proc = run_cli(folder)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue((folder / "out" / "ledger.json").is_file())


class LegalRunTests(unittest.TestCase):
    def test_legal_config_still_runs(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            folder = Path(tmp)
            save(folder / "config.json", base_config(folder))
            proc = run_cli(folder)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            receipt = json.loads((folder / "out" / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "ok")
            self.assertTrue((folder / "out" / "ledger.json").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
