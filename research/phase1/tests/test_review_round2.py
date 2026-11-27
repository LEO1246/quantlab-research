"""Round-2 review fixes: missing bars, event scope, duplicates, availability, benchmarks."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import core
import research_entry as re

WORK = Path(__file__).resolve().parent


def base_config(data_path: Path, root: Path, *, symbols=("A",), sessions=("d0", "d1"), events=None,
                signal=None, decision=None, kind="json") -> Path:
    config = {
        "schema": re.SCHEMA_VERSION, "symbols": list(symbols), "mode": "atomic_skip",
        "initial_cash": "1000", "position_budget": "100", "fee_rate": "0.0003",
        "default_direction_state": "assumed_open",
        "data": {"kind": kind, "path": str(data_path)},
        "tracks": {"signal": {"name": "s", "kind": "raw" if signal is None else "back_adjusted",
                              "source": "x", "snapshot_version": "v1", "available_at": "close"},
                   "execution": {"name": "e", "kind": "raw", "source": "x",
                                 "snapshot_version": "v1", "available_at": "close"}},
        "expected": {"data_sha256": re.sha256_file(data_path)},
        "events": events or [],
    }
    if signal is not None:
        config["data"]["signal_path"] = str(signal)
        config["expected"]["signal_sha256"] = re.sha256_file(signal)
        config["signal_decision"] = decision or {"time_of_day": "15:00:00", "utc_offset": "+08:00"}
    path = root / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def write_json(path: Path, payload) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class MissingBarTests(unittest.TestCase):
    def _data(self, root, extra_row=False):
        rows = [{"symbol": "A", "session": d, "open_milli": 1000, "close_milli": 1000}
                for d in ("d0", "d1")]
        if extra_row:
            rows.append({"symbol": "A", "session": "d1", "open_milli": 1000, "close_milli": 1200})
            rows = [r for i, r in enumerate(rows) if not (r["session"] == "d1" and i == 1)]
        return write_json(root / "data.json", {"sessions": ["d0", "d1"], "rows": rows})

    def test_row_present_for_missing_bar_key_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            data = self._data(root)   # d1 row exists
            config = json.loads(base_config(data, root, events=[{
                "symbol": "A", "session": "d1", "can_buy": False, "can_sell": False,
                "reason": "suspension", "basis": "notice", "missing_bar": True,
                "stale_ok": True, "open_valid_at": "session_open"}]).read_text(encoding="utf-8"))
            with self.assertRaises(re.ConfigError):
                re.load_dataset(config)

    def test_missing_bar_must_block_both_directions(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            data = self._data(root)
            config = json.loads(base_config(data, root, events=[{
                "symbol": "A", "session": "d1", "can_buy": True, "can_sell": False,
                "reason": "x", "basis": "b", "missing_bar": True,
                "stale_ok": True, "open_valid_at": "session_open"}]).read_text(encoding="utf-8"))
            with self.assertRaises(re.ConfigError):
                re.load_dataset(config)

    def test_missing_bar_flag_must_be_boolean(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            data = self._data(root)
            config = json.loads(base_config(data, root, events=[{
                "symbol": "A", "session": "d0", "can_buy": False, "can_sell": False,
                "reason": "x", "basis": "b", "missing_bar": "true",
                "stale_ok": True, "open_valid_at": "session_open"}]).read_text(encoding="utf-8"))
            with self.assertRaises(re.ConfigError):
                re.load_dataset(config)


class EventScopeTests(unittest.TestCase):
    def test_event_outside_the_calendar_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            data = write_json(root / "data.json", {"sessions": ["d0", "d1"], "rows": [
                {"symbol": "A", "session": d, "open_milli": 1000, "close_milli": 1000} for d in ("d0", "d1")]})
            config = json.loads(base_config(data, root, events=[{
                "symbol": "A", "session": "2030-01-03", "can_buy": False, "can_sell": False,
                "reason": "x", "basis": "b", "stale_ok": True, "open_valid_at": "session_open"}]
            ).read_text(encoding="utf-8"))
            with self.assertRaises(re.ConfigError):
                re.load_dataset(config)

    def test_later_open_cannot_trade_at_the_normal_open(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            data = write_json(root / "data.json", {"sessions": ["d0", "d1"], "rows": [
                {"symbol": "A", "session": d, "open_milli": 1000, "close_milli": 1000} for d in ("d0", "d1")]})
            config = json.loads(base_config(data, root, events=[{
                "symbol": "A", "session": "d1", "can_buy": True, "can_sell": True,
                "reason": "resumed 10:30", "basis": "notice", "stale_ok": False,
                "open_valid_at": "later"}]).read_text(encoding="utf-8"))
            with self.assertRaises(re.ConfigError):
                re.load_dataset(config)


class DuplicateTests(unittest.TestCase):
    def test_sqlite_duplicate_rows_are_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            db = root / "daily.sqlite3"
            connection = sqlite3.connect(db)
            connection.execute("CREATE TABLE daily (symbol TEXT, session TEXT, open_milli INTEGER, close_milli INTEGER)")
            connection.executemany("INSERT INTO daily VALUES (?,?,?,?)", [
                ("A", "d0", 1000, 1000), ("A", "d1", 1000, 1000), ("A", "d1", 1000, 1300)])
            connection.commit()
            connection.close()
            sessions = write_json(root / "sessions.json", {"sessions": ["d0", "d1"]})
            config = json.loads(base_config(db, root, kind="sqlite").read_text(encoding="utf-8"))
            config["data"]["sessions_file"] = str(sessions)
            config["expected"]["sessions_sha256"] = re.sha256_file(sessions)
            with self.assertRaises(re.ConfigError):
                re.load_dataset(config)


class SignalAvailabilityTests(unittest.TestCase):
    def _setup(self, root, points, sessions=("2025-01-02", "2025-01-03")):
        data = write_json(root / "data.json", {"sessions": list(sessions), "rows": [
            {"symbol": s, "session": d, "open_milli": 1000, "close_milli": 1000}
            for s in ("A", "B") for d in sessions]})
        sig = write_json(root / "signal.json", {"rows": points})
        return json.loads(base_config(data, root, symbols=("A", "B"), sessions=sessions,
                                      signal=sig).read_text(encoding="utf-8"))

    def test_point_available_after_its_own_session_decision_is_rejected(self):
        # session 2025-01-03 decision is 15:00 on 2025-01-03; a 16:00 point must not be used
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = self._setup(root, [
                {"symbol": "A", "session": "2025-01-02", "close_milli": 100,
                 "available_at": "2025-01-02T15:00:00+08:00"},
                {"symbol": "A", "session": "2025-01-03", "close_milli": 130,
                 "available_at": "2025-01-03T16:00:00+08:00"},
                {"symbol": "B", "session": "2025-01-02", "close_milli": 100,
                 "available_at": "2025-01-02T15:00:00+08:00"},
                {"symbol": "B", "session": "2025-01-03", "close_milli": 100,
                 "available_at": "2025-01-03T15:00:00+08:00"}])
            with self.assertRaises(re.ConfigError):
                re.load_dataset(config)

    def test_missing_per_point_availability_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            data = write_json(root / "data.json", {"sessions": ["2025-01-02"], "rows": [
                {"symbol": "A", "session": "2025-01-02", "open_milli": 1000, "close_milli": 1000}]})
            sig = write_json(root / "signal.json", {"rows": [
                {"symbol": "A", "session": "2025-01-02", "close_milli": 100}]})
            config = json.loads(base_config(data, root, sessions=("2025-01-02",), signal=sig).read_text(encoding="utf-8"))
            with self.assertRaises(re.ConfigError):
                re.load_dataset(config)

    def test_global_decision_time_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = self._setup(root, [
                {"symbol": "A", "session": "2025-01-02", "close_milli": 100,
                 "available_at": "2025-01-02T15:00:00+08:00"},
                {"symbol": "A", "session": "2025-01-03", "close_milli": 120,
                 "available_at": "2025-01-03T15:00:00+08:00"},
                {"symbol": "B", "session": "2025-01-02", "close_milli": 100,
                 "available_at": "2025-01-02T15:00:00+08:00"},
                {"symbol": "B", "session": "2025-01-03", "close_milli": 100,
                 "available_at": "2025-01-03T15:00:00+08:00"}])
            config["signal_decision_time"] = "2025-01-03T23:00:00+08:00"
            with self.assertRaises(re.ConfigError):
                re.load_dataset(config)


class BenchmarkTests(unittest.TestCase):
    def test_one_yuan_capital_omits_the_benchmark_instead_of_going_negative(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            data = root / "data.json"
            payload = json.loads((Path("data/synthetic3.json")).read_text(encoding="utf-8"))
            write_json(data, payload)
            config = json.loads(Path("configs/synthetic3.json").read_text(encoding="utf-8"))
            config["initial_cash"] = "1"
            config["data"]["path"] = str(data)
            config["expected"] = {"data_sha256": re.sha256_file(data)}
            path = root / "config.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            result = re.run(path, root / "out")
            omitted = result["results"].get("omitted_benchmarks", {})
            self.assertTrue(omitted, "benchmarks must be reported as omitted, not silently dropped")
            self.assertTrue(all(reason == "INSUFFICIENT_CASH_FOR_BENCHMARK" for reason in omitted.values()))
            for plan in result["results"].values():
                if not isinstance(plan, dict) or "days" not in plan:
                    continue
                for day in plan["days"]:
                    self.assertGreaterEqual(Decimal(str(day["cash"])), Decimal("0"))
            self.assertIn("基准未覆盖", (root / "out" / "report.md").read_text(encoding="utf-8"))


class ReceiptTests(unittest.TestCase):
    def test_out_of_calendar_event_fails_through_the_full_entry(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            data = write_json(root / "data.json", {"sessions": ["d0", "d1"], "rows": [
                {"symbol": "A", "session": d, "open_milli": 1000, "close_milli": 1000} for d in ("d0", "d1")]})
            config_path = base_config(data, root, events=[{
                "symbol": "A", "session": "2030-01-03", "can_buy": False, "can_sell": False,
                "reason": "x", "basis": "b", "stale_ok": True, "open_valid_at": "session_open"}])
            out = root / "out"
            with self.assertRaises(core.P0):
                re.run(config_path, out)
            receipt = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "rejected")
            self.assertFalse((out / "ledger.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
