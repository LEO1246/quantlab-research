"""Regression tests for the four review findings (round 1)."""

from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import core
import research_entry as re

WORK = Path(__file__).resolve().parent
RATE = Decimal("0.0003")


def make_dataset(sessions, rows, events=None, state="assumed_open", signal=None):
    execution, opens = {s: {} for s in sessions}, {s: {} for s in sessions}
    for r in rows:
        execution[r["session"]][r["symbol"]] = r["close"]
        opens[r["session"]][r["symbol"]] = r["open"]
    track = core.Track("t", "raw", "synthetic", "v1", "close")
    ev = {(e.symbol, e.session): e for e in (events or [])}
    sig = signal if signal is not None else execution
    return core.Dataset(sessions, sig, execution, track, track, opens, ev, state, tuple(sorted(execution[sessions[0]])))


class OpenPathTests(unittest.TestCase):
    """Finding 1: the open must not peek at today's close."""

    def test_today_close_does_not_change_todays_buy(self):
        sessions = ["d0", "d1"]
        base = [
            {"symbol": "A", "session": "d0", "open": 4000, "close": 4000},
            {"symbol": "C", "session": "d0", "open": 4000, "close": 4000},
            {"symbol": "A", "session": "d1", "open": 4000, "close": 4000},
            {"symbol": "C", "session": "d1", "open": 4000, "close": 4000},
        ]
        blocked = [core.Event("A", "d1", False, False, "open halt", "notice", True)]

        def run_with_close(close_today):
            rows = [dict(r) for r in base]
            for r in rows:
                if r["symbol"] == "A" and r["session"] == "d1":
                    r["close"] = close_today
            ds = make_dataset(sessions, rows, blocked)
            book = core.Book(Decimal("500"))
            book.add("A", 100, "d0")
            record = core.execute(book, {"A": 0, "C": 100}, "d1", ds, "per_symbol", Decimal("0"), Decimal("1000"))
            return record, book

        low, book_low = run_with_close(4000)
        high, book_high = run_with_close(8000)
        self.assertEqual(low["status"], "EXECUTED")
        self.assertEqual(high["status"], low["status"])
        self.assertEqual(book_low.cash, book_high.cash)
        self.assertEqual([t["symbol"] for t in low["trades"]], [t["symbol"] for t in high["trades"]])
        self.assertEqual(book_low.cash, Decimal("100.00"))

    def test_future_perturbation_does_not_change_history(self):
        sessions = ["d0", "d1", "d2"]
        rows = [{"symbol": s, "session": d, "open": 1000, "close": 1000}
                for s in ("A", "B") for d in sessions]
        ds1 = make_dataset(sessions, rows)
        mutated = [dict(r) for r in rows]
        for r in mutated:
            if r["session"] == "d2":
                r["close"] = 9999
        ds2 = make_dataset(sessions, mutated)
        book1, book2 = core.Book(Decimal("100000")), core.Book(Decimal("100000"))
        r1 = core.execute(book1, {"A": 100}, "d1", ds1, "atomic_skip", RATE, Decimal("100000"))
        r2 = core.execute(book2, {"A": 100}, "d1", ds2, "atomic_skip", RATE, Decimal("100000"))
        self.assertEqual(r1["trades"], r2["trades"])


class TrackTests(unittest.TestCase):
    """Finding 2: back_adjusted without its own data must be rejected."""

    def _config(self, root: Path, signal_kind: str, include_signal: bool = False) -> Path:
        payload = {"sessions": ["2025-01-02", "2025-01-03"],
                   "rows": [{"symbol": s, "session": d, "open_milli": 1000, "close_milli": 1000}
                            for s in ("A",) for d in ("2025-01-02", "2025-01-03")]}
        (root / "data.json").write_text(json.dumps(payload), encoding="utf-8")
        if include_signal:
            sig = {"rows": [{"symbol": "A", "session": "2025-01-02", "close_milli": 100,
                             "available_at": "2025-01-02T14:30:00+08:00"}]}
            (root / "signal.json").write_text(json.dumps(sig), encoding="utf-8")
        config = {
            "schema": re.SCHEMA_VERSION, "symbols": ["A"], "mode": "atomic_skip",
            "initial_cash": "1000", "position_budget": "100", "fee_rate": "0.0003",
            "default_direction_state": "assumed_open",
            "data": {"kind": "json", "path": str(root / "data.json")},
            "tracks": {"signal": {"name": "s", "kind": signal_kind, "source": "x",
                                  "snapshot_version": "v1", "available_at": "close"},
                       "execution": {"name": "e", "kind": "raw", "source": "x",
                                     "snapshot_version": "v1", "available_at": "close"}},
            "events": [],
        }
        if include_signal:
            config["data"]["signal_path"] = str(root / "signal.json")
            config["signal_decision"] = {"time_of_day": "15:00:00", "utc_offset": "+08:00"}
        path = root / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return path

    def test_back_adjusted_without_source_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            with self.assertRaises(re.ConfigError):
                re.load_dataset(json.loads(self._config(root, "back_adjusted").read_text(encoding="utf-8")))

    def test_partial_back_adjusted_track_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = json.loads(self._config(root, "back_adjusted", include_signal=True).read_text(encoding="utf-8"))
            with self.assertRaises(re.ConfigError):
                re.load_dataset(config)   # only d0 supplied, d1 missing

    def test_complete_back_adjusted_track_loads(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = json.loads(self._config(root, "back_adjusted", include_signal=True).read_text(encoding="utf-8"))
            sig = {"rows": [{"symbol": "A", "session": "2025-01-02", "close_milli": 100,
                             "available_at": "2025-01-02T14:30:00+08:00"},
                            {"symbol": "A", "session": "2025-01-03", "close_milli": 120,
                             "available_at": "2025-01-03T14:30:00+08:00"}]}
            (root / "signal.json").write_text(json.dumps(sig), encoding="utf-8")
            ds = re.load_dataset(config)
            self.assertEqual(ds.signal["2025-01-03"]["A"], 120)
            self.assertEqual(ds.execution["2025-01-03"]["A"], 1000)

    def test_raw_signal_binds_to_execution(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            ds = re.load_dataset(json.loads(self._config(root, "raw").read_text(encoding="utf-8")))
            self.assertIs(ds.signal, ds.execution)


class FrozenInputTests(unittest.TestCase):
    """Finding 3: inputs are verified against pinned digests and structural checks."""

    def _run_config(self, root: Path, mutate=None) -> Path:
        payload = {"sessions": ["d0", "d1"],
                   "rows": [{"symbol": s, "session": d, "open_milli": 1000, "close_milli": 1000}
                            for s in ("A", "B") for d in ("d0", "d1")]}
        data_path = root / "data.json"
        data_path.write_text(json.dumps(payload), encoding="utf-8")
        config = {
            "schema": re.SCHEMA_VERSION, "symbols": ["A", "B"], "mode": "atomic_skip",
            "initial_cash": "1000", "position_budget": "100", "fee_rate": "0.0003",
            "default_direction_state": "assumed_open",
            "data": {"kind": "json", "path": str(data_path)},
            "tracks": {"signal": {"name": "s", "kind": "raw", "source": "x",
                                  "snapshot_version": "v1", "available_at": "close"},
                       "execution": {"name": "e", "kind": "raw", "source": "x",
                                     "snapshot_version": "v1", "available_at": "close"}},
            "expected": {"data_sha256": re.sha256_file(data_path)},
            "events": [],
        }
        if mutate:
            mutate(config)
        path = root / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return path

    def test_digest_mismatch_is_rejected_with_receipt(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = self._run_config(root, lambda c: c["expected"].update({"data_sha256": "0" * 64}))
            out = root / "out"
            with self.assertRaises(core.P0):
                re.run(config, out)
            receipt = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "rejected")
            self.assertIn("digest mismatch", receipt["error"]["message"])
            self.assertFalse((out / "ledger.json").exists())

    def test_duplicate_row_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config_path = self._run_config(root)
            payload = json.loads((root / "data.json").read_text(encoding="utf-8"))
            payload["rows"].append(dict(payload["rows"][0]))
            (root / "data.json").write_text(json.dumps(payload), encoding="utf-8")
            config = json.loads(config_path.read_text(encoding="utf-8"))
            config["expected"]["data_sha256"] = re.sha256_file(root / "data.json")
            config_path.write_text(json.dumps(config), encoding="utf-8")
            with self.assertRaises(core.P0):
                re.run(config_path, root / "out")

    def test_undeclared_symbol_in_dataset_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            payload = {"sessions": ["d0"], "rows": [
                {"symbol": "A", "session": "d0", "open_milli": 1000, "close_milli": 1000},
                {"symbol": "Z", "session": "d0", "open_milli": 1000, "close_milli": 1000}]}
            (root / "data.json").write_text(json.dumps(payload), encoding="utf-8")
            config = {
                "schema": re.SCHEMA_VERSION, "symbols": ["A"], "mode": "atomic_skip",
                "initial_cash": "1000", "position_budget": "100", "fee_rate": "0.0003",
                "default_direction_state": "assumed_open",
                "data": {"kind": "json", "path": str(root / "data.json")},
                "tracks": {"signal": {"name": "s", "kind": "raw", "source": "x",
                                      "snapshot_version": "v1", "available_at": "close"},
                           "execution": {"name": "e", "kind": "raw", "source": "x",
                                         "snapshot_version": "v1", "available_at": "close"}},
                "expected": {"data_sha256": re.sha256_file(root / "data.json")},
                "events": []}
            path = root / "config.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            with self.assertRaises(core.P0):
                re.run(path, root / "out")


class UnknownStateTests(unittest.TestCase):
    """Finding 4: no coverage means no trade."""

    def setUp(self):
        self.sessions = ["d0", "d1"]
        self.rows = [{"symbol": s, "session": d, "open": 1000, "close": 1000}
                     for s in ("A",) for d in self.sessions]

    def test_unknown_state_blocks_trading(self):
        ds = make_dataset(self.sessions, self.rows, state="unknown")
        book = core.Book(Decimal("1000"))
        record = core.execute(book, {"A": 100}, "d1", ds, "atomic_skip", RATE, Decimal("1000"))
        self.assertEqual(record["status"], "SKIPPED")
        self.assertIn("STATE_UNKNOWN", record["reason"])

    def test_assumed_open_allows_trading(self):
        ds = make_dataset(self.sessions, self.rows, state="assumed_open")
        book = core.Book(Decimal("1000"))
        record = core.execute(book, {"A": 100}, "d1", ds, "atomic_skip", RATE, Decimal("1000"))
        self.assertEqual(record["status"], "EXECUTED")

    def test_declared_event_overrides_default(self):
        ds = make_dataset(self.sessions, self.rows, state="assumed_open", events=[
            core.Event("A", "d1", True, False, "sell halted", "notice")])
        book = core.Book(Decimal("1000"))
        buy = core.execute(core.Book(Decimal("1000")), {"A": 100}, "d1", ds, "atomic_skip", RATE, Decimal("1000"))
        self.assertEqual(buy["status"], "EXECUTED")
        book.add("A", 100, "d0")
        sell = core.execute(book, {}, "d1", ds, "atomic_skip", RATE, Decimal("1000"))
        self.assertEqual(sell["status"], "SKIPPED")

    def test_non_boolean_event_flag_is_rejected(self):
        import tempfile as _tf
        with _tf.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            data = root / "data.json"
            data.write_text(json.dumps({"sessions": ["2025-01-02", "2025-01-03"], "rows": [
                {"symbol": "A", "session": s, "open_milli": 1000, "close_milli": 1000}
                for s in ("2025-01-02", "2025-01-03")]}), encoding="utf-8")
            config = {
                "schema": re.SCHEMA_VERSION, "symbols": ["A"], "mode": "atomic_skip",
                "initial_cash": "1000", "position_budget": "100", "fee_rate": "0.0003",
                "default_direction_state": "unknown",
                "data": {"kind": "json", "path": str(data)},
                "tracks": {"signal": {"name": "s", "kind": "raw", "source": "x",
                                      "snapshot_version": "v1", "available_at": "close"},
                           "execution": {"name": "e", "kind": "raw", "source": "x",
                                         "snapshot_version": "v1", "available_at": "close"}},
                "expected": {"data_sha256": re.sha256_file(data)},
                "events": [{"symbol": "A", "session": "2025-01-02", "can_buy": "yes",
                            "can_sell": True, "reason": "r", "basis": "b",
                            "open_valid_at": "session_open"}],
            }
            path = root / "config.json"
            path.write_text(json.dumps(config), encoding="utf-8")
            out = root / "out"
            with self.assertRaises(re.ConfigError) as ctx:
                re.run(path, out)
            self.assertIn("booleans", str(ctx.exception))
            receipt = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "rejected")
            self.assertFalse((out / "ledger.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
