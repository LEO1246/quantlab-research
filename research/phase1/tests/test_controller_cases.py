"""Controller round-3 counterexamples, frozen as failing expectations through the full entry."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import core
import research_entry as re

WORK = Path(__file__).resolve().parent
SESSIONS = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
SYMBOLS = ["SYN.A", "SYN.B"]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_case(root: Path, *, missing: bool, future_point: bool, legal: bool = False) -> Path:
    raw, adj = [], []
    for i, day in enumerate(SESSIONS):
        for symbol in SYMBOLS:
            if not (missing and day == SESSIONS[1] and symbol == "SYN.A"):
                raw.append({"symbol": symbol, "session": day, "open_milli": 1000, "close_milli": 1000})
            price = 1000 + 100 * i if symbol == "SYN.A" else 1000
            available = f"{day}T14:30:00+08:00"
            if future_point and not missing and day == SESSIONS[1] and symbol == "SYN.A":
                available = "2025-01-06T16:00:00+08:00"   # after the 01-03 decision and after the 01-06 open
            adj.append({"symbol": symbol, "session": day, "close_milli": price, "available_at": available})

    (root / "raw.json").write_text(json.dumps({"sessions": SESSIONS, "rows": raw}), encoding="utf-8")
    (root / "signal.json").write_text(json.dumps({"rows": adj}), encoding="utf-8")

    config = {
        "schema": re.SCHEMA_VERSION, "symbols": SYMBOLS, "mode": "atomic_skip",
        "initial_cash": "100000", "position_budget": "10000", "fee_rate": "0.0003",
        "default_direction_state": "assumed_open",
        "window": {"first": SESSIONS[0], "last": SESSIONS[-1]},
        "data": {"kind": "json", "path": str(root / "raw.json"), "signal_path": str(root / "signal.json")},
        "tracks": {"signal": {"name": "adj", "kind": "back_adjusted", "source": "synthetic",
                              "snapshot_version": "v1", "available_at": "close"},
                   "execution": {"name": "raw", "kind": "raw", "source": "synthetic",
                                 "snapshot_version": "v1", "available_at": "close"}},
        "signal_decision": {"time_of_day": "15:00:00", "utc_offset": "+08:00"},
        "expected": {"data_sha256": sha(root / "raw.json"), "signal_sha256": sha(root / "signal.json"),
                     "sessions_sha256": "unused"},
        "events": ([{"symbol": "SYN.A", "session": SESSIONS[1], "can_buy": False, "can_sell": False,
                     "reason": "halt", "basis": "synthetic", "open_valid_at": "session_open",
                     "missing_bar": True, "stale_ok": True}] if missing else []),
    }
    path = root / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


class ControllerCounterexamples(unittest.TestCase):
    def test_future_point_must_be_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = build_case(root, missing=False, future_point=True)
            out = root / "run"
            with self.assertRaises(core.P0):
                re.run(config, out)
            receipt = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "rejected")
            self.assertIn("decision time", receipt["error"]["message"])
            self.assertFalse((out / "ledger.json").exists())
            self.assertFalse((out / "report.md").exists())

    def test_missing_bar_adjusted_point_must_be_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = build_case(root, missing=True, future_point=False)
            out = root / "run"
            with self.assertRaises(core.P0):
                re.run(config, out)
            receipt = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "rejected")
            self.assertIn("missing-bar", receipt["error"]["message"])
            self.assertFalse((out / "ledger.json").exists())

    def test_legal_same_day_track_runs_and_selects_the_rising_symbol(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = build_case(root, missing=False, future_point=False, legal=True)
            result = re.run(config, root / "run")
            days = result["results"]["rotation"]["days"]
            by_day = {d["session"]: d for d in days}
            # SYN.A rises 1000 -> 1100 on 01-03, so the 01-06 open buys it
            self.assertEqual(by_day["2025-01-06"]["execution"]["status"], "EXECUTED")
            self.assertEqual(by_day["2025-01-06"]["execution"]["trades"][0]["symbol"], "SYN.A")
            self.assertTrue((root / "run" / "ledger.json").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
