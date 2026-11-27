"""Round-4 review: track timing, target-free locks, benchmark locks, report fidelity."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import core
import research_entry as re

WORK = Path(__file__).resolve().parent
SESSIONS = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]
SYMBOLS = ["A", "B"]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dataset(rows, events=(), state="assumed_open"):
    execution, opens = {s: {} for s in SESSIONS}, {s: {} for s in SESSIONS}
    for symbol, session, open_milli, close_milli in rows:
        execution[session][symbol] = close_milli
        opens[session][symbol] = open_milli
    track = core.Track("t", "raw", "synthetic", "v1", "close")
    ev = {(e.symbol, e.session): e for e in events}
    return core.Dataset(SESSIONS, execution, execution, track, track, opens, ev, state, tuple(SYMBOLS))


class TargetFreeLockTests(unittest.TestCase):
    def test_held_suspended_position_is_locked_even_without_a_target(self):
        rows = [(s, d, 1000, 1000) for s in SYMBOLS for d in SESSIONS]
        ds = dataset(rows, [core.Event("A", SESSIONS[2], False, False, "halt", "notice", True)])
        book = core.Book(Decimal("5000"))
        book.add("A", 100, SESSIONS[0])
        record = core.execute(book, None, SESSIONS[2], ds, "per_symbol", Decimal("0.0003"), Decimal("6000"))
        self.assertEqual(record["status"], "NO_TARGET")
        self.assertEqual([l["symbol"] for l in record["locked"]], ["A"])
        frozen = core.locked_exposure(book, ds, SESSIONS[2], record["locked"])
        self.assertEqual(frozen, Decimal("100.00"))
        self.assertEqual(book.cash, Decimal("5000"))     # occupancy never touches cash

    def test_benchmark_reports_locked_exposure(self):
        rows = [(s, d, 1000, 1000) for s in SYMBOLS for d in SESSIONS]
        ds = dataset(rows, [core.Event("A", SESSIONS[3], False, False, "halt", "notice", True)])
        days, omitted = re.buy_and_hold({"initial_cash": "1000000", "fee_rate": "0.0003"}, ds, "A",
                                        Decimal("0.0003"), Decimal("10000"))
        self.assertIsNone(omitted)
        by_day = {d["session"]: d for d in days}
        self.assertEqual(by_day[SESSIONS[2]]["locked_exposure"], Decimal("0.00"))  # entry-day record has no lock
        self.assertGreater(by_day[SESSIONS[3]]["locked_exposure"], Decimal("0"))


class TrackTimingTests(unittest.TestCase):
    def _config(self, root: Path, *, execution_available="close", time_of_day="15:00:00",
                utc_offset="+08:00") -> Path:
        rows = [{"symbol": s, "session": d, "open_milli": 1000, "close_milli": 1000}
                for s in SYMBOLS for d in SESSIONS]
        (root / "raw.json").write_text(json.dumps({"sessions": SESSIONS, "rows": rows}), encoding="utf-8")
        adj = {"rows": [{"symbol": s, "session": d, "close_milli": 1000,
                         "available_at": f"{d}T14:30:00+08:00"} for s in SYMBOLS for d in SESSIONS]}
        (root / "signal.json").write_text(json.dumps(adj), encoding="utf-8")
        config = {
            "schema": re.SCHEMA_VERSION, "symbols": SYMBOLS, "mode": "atomic_skip",
            "initial_cash": "100000", "position_budget": "10000", "fee_rate": "0.0003",
            "default_direction_state": "assumed_open",
            "window": {"first": SESSIONS[0], "last": SESSIONS[-1]},
            "data": {"kind": "json", "path": str(root / "raw.json"),
                     "signal_path": str(root / "signal.json")},
            "tracks": {"signal": {"name": "adj", "kind": "back_adjusted", "source": "synthetic",
                                  "snapshot_version": "v1", "available_at": "close"},
                       "execution": {"name": "raw", "kind": "raw", "source": "synthetic",
                                     "snapshot_version": "v1", "available_at": execution_available}},
            "signal_decision": {"time_of_day": time_of_day, "utc_offset": utc_offset},
            "expected": {"data_sha256": sha(root / "raw.json"), "signal_sha256": sha(root / "signal.json")},
            "events": [],
        }
        path = root / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return path

    def test_unsupported_execution_timing_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = self._config(root, execution_available="next_session_after_open")
            out = root / "run"
            with self.assertRaises(core.P0):
                re.run(config, out)
            receipt = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "rejected")
            self.assertIn("unsupported price timing", receipt["error"]["message"])
            self.assertFalse((out / "ledger.json").exists())

    def test_decision_before_the_close_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            with self.assertRaises(re.ConfigError):
                re.load_dataset(json.loads(self._config(root, time_of_day="14:30:00").read_text(encoding="utf-8")))

    def test_offset_shift_does_not_smuggle_an_intraday_decision(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            # 06:30Z == 14:30 local, still before the close
            with self.assertRaises(re.ConfigError):
                re.load_dataset(json.loads(self._config(root, time_of_day="06:30:00",
                                                        utc_offset="+00:00").read_text(encoding="utf-8")))

    def test_close_decision_in_another_offset_is_accepted(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            ds = re.load_dataset(json.loads(self._config(root, time_of_day="07:00:00",
                                                         utc_offset="+00:00").read_text(encoding="utf-8")))
            self.assertEqual(ds.signal_track.kind, "back_adjusted")


class ReportFidelityTests(unittest.TestCase):
    def test_report_states_the_actual_track_kinds(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            rows = [{"symbol": s, "session": d, "open_milli": 1000, "close_milli": 1000}
                    for s in SYMBOLS for d in SESSIONS]
            (root / "raw.json").write_text(json.dumps({"sessions": SESSIONS, "rows": rows}), encoding="utf-8")
            adj = {"rows": [{"symbol": s, "session": d, "close_milli": 1000,
                             "available_at": f"{d}T14:30:00+08:00"} for s in SYMBOLS for d in SESSIONS]}
            (root / "signal.json").write_text(json.dumps(adj), encoding="utf-8")
            config = {
                "schema": re.SCHEMA_VERSION, "symbols": SYMBOLS, "mode": "atomic_skip",
                "initial_cash": "100000", "position_budget": "10000", "fee_rate": "0.0003",
                "default_direction_state": "assumed_open",
                "window": {"first": SESSIONS[0], "last": SESSIONS[-1]},
                "data": {"kind": "json", "path": str(root / "raw.json"),
                         "signal_path": str(root / "signal.json")},
                "tracks": {"signal": {"name": "adj", "kind": "back_adjusted", "source": "synthetic",
                                      "snapshot_version": "adj/v1", "available_at": "close"},
                           "execution": {"name": "raw", "kind": "raw", "source": "synthetic",
                                         "snapshot_version": "raw/v1", "available_at": "close"}},
                "signal_decision": {"time_of_day": "15:00:00", "utc_offset": "+08:00"},
                "expected": {"data_sha256": sha(root / "raw.json"), "signal_sha256": sha(root / "signal.json")},
                "events": [{"symbol": "A", "session": SESSIONS[3], "can_buy": False, "can_sell": False,
                            "reason": "halt", "basis": "synthetic", "open_valid_at": "session_open",
                            "missing_bar": False, "stale_ok": True}],
            }
            path = root / "config.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            re.run(path, root / "run")
            text = (root / "run" / "report.md").read_text(encoding="utf-8")
            self.assertIn("back_adjusted", text)
            self.assertIn("raw", text)
            self.assertIn("声明了 1 条方向状态", text)
            self.assertNotIn("本区间无停牌、无跳过、无锁仓", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
