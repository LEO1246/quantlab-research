"""Stage-1 entry tests: hand case, dual track, direction locks, audit, determinism."""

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


def dataset(rows, sessions, events=None, signal_rows=None):
    execution = {s: {} for s in sessions}
    opens = {s: {} for s in sessions}
    for r in rows:
        execution[r["session"]][r["symbol"]] = r["close"]
        opens[r["session"]][r["symbol"]] = r["open"]
    signal = {s: dict(execution[s]) for s in sessions}
    for r in signal_rows or []:
        signal.setdefault(r["session"], {})[r["symbol"]] = r["close"]
    track = core.Track("t", "raw", "synthetic", "v1", "close")
    ev = {(e.symbol, e.session): e for e in (events or [])}
    return core.Dataset(sessions, signal, execution, track, track, opens, ev,
                        "assumed_open", tuple(sorted({r["symbol"] for r in rows})))


class HandCaseTests(unittest.TestCase):
    def setUp(self):
        self.sessions = ["d0", "d1"]
        rows = [
            {"symbol": "A", "session": "d0", "open": 4000, "close": 4000},
            {"symbol": "B", "session": "d0", "open": 2000, "close": 2000},
            {"symbol": "B", "session": "d1", "open": 2000, "close": 2000},
            {"symbol": "C", "session": "d1", "open": 4000, "close": 4000},
        ]
        self.ds = dataset(rows, self.sessions, events=[
            core.Event("A", "d1", can_buy=False, can_sell=False,
                       reason="full-day suspension", basis="notice", stale_ok=True)])
        self.book = core.Book(Decimal("300"))
        self.book.add("A", 100, "d0")
        self.book.add("B", 100, "d0")

    def test_per_symbol_locks_only_the_restricted_leg(self):
        record = core.execute(self.book, {"A": 0, "B": 0, "C": 100}, "d1", self.ds,
                              "per_symbol", RATE, Decimal("900"))
        self.assertEqual(record["status"], "EXECUTED")
        self.assertEqual(record["locked"][0]["symbol"], "A")
        self.assertEqual(sum(l["fee"] for l in record["trades"]), Decimal("0.18"))
        self.assertEqual(self.book.cash, Decimal("99.82"))
        self.assertEqual(self.book.quantity("A"), 100)
        self.assertEqual(self.book.quantity("C"), 100)
        value, stale = core.value_positions(self.book, self.ds, "d1")
        self.assertEqual(stale, ["A"])
        self.assertEqual(value, Decimal("800.00"))
        self.assertEqual(self.book.cash + value, Decimal("899.82"))

    def test_atomic_skip_takes_no_leg_and_no_fee(self):
        record = core.execute(self.book, {"A": 0, "B": 0, "C": 100}, "d1", self.ds,
                              "atomic_skip", RATE, Decimal("900"))
        self.assertEqual(record["status"], "SKIPPED")
        self.assertEqual(record["trades"], [])
        self.assertEqual(self.book.cash, Decimal("300"))
        value, _ = core.value_positions(self.book, self.ds, "d1")
        self.assertEqual(self.book.cash + value, Decimal("900.00"))

    def test_locked_exposure_is_not_deducted_from_cash_twice(self):
        record = core.execute(self.book, {"A": 0, "B": 0, "C": 100}, "d1", self.ds,
                              "per_symbol", RATE, Decimal("900"))
        frozen = core.locked_exposure(self.book, self.ds, "d1", record["locked"])
        self.assertEqual(frozen, Decimal("400.00"))
        self.assertEqual(self.book.cash, Decimal("99.82"))   # cash already net of trades only once


class DualTrackTests(unittest.TestCase):
    def test_selection_uses_signal_track_and_sizing_uses_raw_close(self):
        sessions = ["d0", "d1", "d2"]
        rows = [
            {"symbol": "A", "session": "d0", "open": 2000, "close": 2000},
            {"symbol": "B", "session": "d0", "open": 1000, "close": 1000},
            {"symbol": "A", "session": "d1", "open": 1500, "close": 1000},   # raw falls 2.00 -> 1.00
            {"symbol": "B", "session": "d1", "open": 1000, "close": 1000},
            {"symbol": "A", "session": "d2", "open": 1050, "close": 1040},   # next-day open 1.05
            {"symbol": "B", "session": "d2", "open": 1000, "close": 1000},
        ]
        # signal track says A rises 100 -> 120 while raw falls 2.00 -> 1.00
        ds = dataset(rows, sessions, signal_rows=[
            {"symbol": "A", "session": "d0", "close": 100},
            {"symbol": "A", "session": "d1", "close": 120},
            {"symbol": "B", "session": "d0", "close": 100},
            {"symbol": "B", "session": "d1", "close": 100},
        ])
        ranking = core.rank(ds.signal["d0"], ds.signal["d1"])
        self.assertEqual(ranking[0], "A")
        shares = core.shares_for(ds.execution["d1"]["A"], Decimal("1000"))
        self.assertEqual(shares, 1000)       # 1,000 / 1.00 -> 1,000 shares, from the RAW close
        book = core.Book(Decimal("2000"))   # portfolio cash is ample; 1,000 is the sizing budget
        record = core.execute(book, {"A": shares}, "d2", ds, "atomic_skip", RATE, Decimal("2000"))
        leg = record["trades"][0]
        self.assertEqual(leg["price_milli"], 1050)                 # fill at the next open
        self.assertEqual(leg["turnover"], Decimal("1050.00"))
        self.assertEqual(leg["fee"], Decimal("0.32"))              # 0.315 -> HALF_UP
        value, _ = core.value_positions(book, ds, "d2")
        self.assertEqual(value, Decimal("1040.00"))                # mark at the raw close


class DirectionAndOrderTests(unittest.TestCase):
    def setUp(self):
        self.sessions = ["d0", "d1"]
        self.rows = [
            {"symbol": "A", "session": "d0", "open": 2000, "close": 2000},
            {"symbol": "B", "session": "d0", "open": 2000, "close": 2000},
            {"symbol": "A", "session": "d1", "open": 2000, "close": 2000},
            {"symbol": "B", "session": "d1", "open": 2000, "close": 2000},
        ]

    def test_sell_only_when_buy_is_blocked(self):
        ds = dataset(self.rows, self.sessions, events=[
            core.Event("B", "d1", can_buy=False, can_sell=True, reason="buy halt", basis="notice")])
        book = core.Book(Decimal("1000"))
        book.add("A", 100, "d0")
        record = core.execute(book, {"A": 0, "B": 100}, "d1", ds, "atomic_skip", RATE, Decimal("1000"))
        self.assertEqual(record["status"], "SKIPPED")
        self.assertEqual(book.cash, Decimal("1000"))

    def test_buy_only_when_sell_is_blocked(self):
        ds = dataset(self.rows, self.sessions, events=[
            core.Event("A", "d1", can_buy=True, can_sell=False, reason="sell halt", basis="notice")])
        book = core.Book(Decimal("1000"))
        book.add("A", 100, "d0")
        record = core.execute(book, {"A": 0, "B": 100}, "d1", ds, "atomic_skip", RATE, Decimal("1000"))
        self.assertEqual(record["status"], "SKIPPED")

    def test_same_day_buy_cannot_be_sold(self):
        ds = dataset(self.rows, self.sessions)
        book = core.Book(Decimal("100000"))
        book.add("A", 100, "d1")
        record = core.execute(book, {"A": 0}, "d1", ds, "atomic_skip", RATE, Decimal("100000"))
        self.assertEqual(record["status"], "SKIPPED")
        self.assertIn("UNSELLABLE", record["reason"])

    def test_sell_proceeds_fund_the_buy_but_never_overdraft(self):
        ds = dataset(self.rows, self.sessions)
        book = core.Book(Decimal("0"))
        book.add("A", 100, "d0")
        # 199.94 comes in, 200.06 is needed -> the group must not execute on a 0.12 shortfall
        record = core.execute(book, {"A": 0, "B": 100}, "d1", ds, "atomic_skip", RATE, Decimal("200"))
        self.assertEqual(record["status"], "SKIPPED")
        self.assertEqual(record["reason"], "INSUFFICIENT_CASH")
        self.assertEqual(book.cash, Decimal("0"))

        funded = core.Book(Decimal("1"))
        funded.add("A", 100, "d0")
        record = core.execute(funded, {"A": 0, "B": 100}, "d1", ds, "atomic_skip", RATE, Decimal("201"))
        self.assertEqual(record["status"], "EXECUTED")
        self.assertEqual(funded.cash, Decimal("0.88"))   # 1 + 199.94 - 200.06

    def test_no_target_never_liquidates(self):
        ds = dataset(self.rows, self.sessions)
        book = core.Book(Decimal("1000"))
        book.add("A", 100, "d0")
        record = core.execute(book, None, "d1", ds, "per_symbol", RATE, Decimal("1200"))
        self.assertEqual(record["status"], "NO_TARGET")
        self.assertEqual(book.quantity("A"), 100)


class AuditTests(unittest.TestCase):
    def _write(self, root: Path, data_path: str, sessions: list[str]) -> Path:
        payload = {"sessions": sessions, "rows": [
            {"symbol": s, "session": d, "open_milli": 1000, "close_milli": 1000}
            for s in ("A", "B") for d in sessions]}
        (root / "data.json").write_text(json.dumps(payload), encoding="utf-8")
        config = {
            "schema": re.SCHEMA_VERSION, "symbols": ["A", "B"], "mode": "atomic_skip",
            "initial_cash": "100000", "position_budget": "10000", "fee_rate": "0.0003",
            "default_direction_state": "assumed_open",
            "data": {"kind": "json", "path": data_path},
            "tracks": {"signal": {"name": "s", "kind": "raw", "source": "synthetic",
                                  "snapshot_version": "v1", "available_at": "close"},
                       "execution": {"name": "e", "kind": "raw", "source": "synthetic",
                                     "snapshot_version": "v1", "available_at": "close"}},
            "expected": {"data_sha256": re.sha256_file(Path(data_path)) if Path(data_path).is_file() else "0" * 64},
            "events": [],
        }
        path = root / "config.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return path

    def test_missing_input_is_rejected_with_receipt_and_no_ledger(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = self._write(root, str(root / "absent.json"), ["d0", "d1", "d2"])
            out = root / "out"
            with self.assertRaises(core.P0):
                re.run(config, out)
            receipt = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "rejected")
            self.assertIsNone(receipt["inputs"]["data"]["sha256"])
            self.assertIn("unreadable", receipt["inputs"]["data"]["reason"])
            self.assertFalse((out / "ledger.json").exists())

    def test_two_runs_identical_and_no_overwrite(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = self._write(root, str(root / "data.json"), ["d0", "d1", "d2"])
            re.run(config, root / "a")
            re.run(config, root / "b")
            self.assertEqual((root / "a" / "ledger.json").read_bytes(),
                             (root / "b" / "ledger.json").read_bytes())
            with self.assertRaises(core.P0):
                re.run(config, root / "a")

    def test_receipt_carries_code_and_input_hashes(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            config = self._write(root, str(root / "data.json"), ["d0", "d1", "d2"])
            re.run(config, root / "out")
            receipt = json.loads((root / "out" / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "ok")
            self.assertTrue(receipt["code"]["entry"])
            self.assertTrue(receipt["code"]["core"])
            self.assertEqual(receipt["inputs"]["data"]["sha256"],
                             re.sha256_file(root / "data.json"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
