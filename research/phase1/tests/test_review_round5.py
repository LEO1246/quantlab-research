"""Review round-2 counterexamples: retained budget, T+1 locks, suspension filter, Q1."""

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


def dataset(sessions, rows, events=()):
    execution, opens = {s: {} for s in sessions}, {s: {} for s in sessions}
    for symbol, session, open_milli, close_milli in rows:
        execution[session][symbol] = close_milli
        opens[session][symbol] = open_milli
    track = core.Track("t", "raw", "synthetic", "v1", "close")
    ev = {(e.symbol, e.session): e for e in events}
    return core.Dataset(sessions, execution, execution, track, track, opens, ev,
                        "assumed_open", tuple(sorted({r[0] for r in rows})))


class RetainedBudgetTests(unittest.TestCase):
    def test_retained_position_consumes_the_nominal_budget(self):
        sessions = ["d0", "d1"]
        rows = [("A", "d0", 1000, 1000), ("B", "d0", 1000, 1000),
                ("A", "d1", 1000, 1000), ("B", "d1", 1000, 1000)]
        ds = dataset(sessions, rows)
        book = core.Book(Decimal("1000"))
        book.add("A", 100, "d0")          # retained: 100 shares x 1.00 = 100
        record = core.execute(book, {"A": 100, "B": 100}, "d1", ds, "per_symbol", RATE,
                              Decimal("150"))
        self.assertEqual(record["trades"], [])
        self.assertEqual(record["rejected_buys"][0]["reason"], "BUDGET_EXCEEDED")
        self.assertEqual(book.quantity("B"), 0)

    def test_retained_value_is_not_deducted_from_cash_twice(self):
        sessions = ["d0", "d1"]
        rows = [("A", "d0", 1000, 1000), ("A", "d1", 1000, 1000)]
        ds = dataset(sessions, rows)
        book = core.Book(Decimal("50"))
        book.add("A", 100, "d0")
        core.execute(book, {"A": 100}, "d1", ds, "per_symbol", RATE, Decimal("1000"))
        self.assertEqual(book.cash, Decimal("50"))


class LockTests(unittest.TestCase):
    def test_t_plus_one_holding_is_locked_without_a_target(self):
        sessions = ["d0", "d1"]
        rows = [("A", "d0", 1000, 1000), ("A", "d1", 1000, 1000)]
        ds = dataset(sessions, rows)
        book = core.Book(Decimal("1000"))
        book.add("A", 100, "d1")          # bought today -> not sellable today
        locks = core.held_locks(book, ds, "d1")
        self.assertEqual([l["symbol"] for l in locks], ["A"])
        record = core.execute(book, None, "d1", ds, "per_symbol", RATE, Decimal("1000"))
        self.assertEqual(record["status"], "NO_TARGET")
        self.assertGreater(core.locked_exposure(book, ds, "d1", record["locked"]), Decimal("0"))

    def test_double_block_counts_once(self):
        sessions = ["d0", "d1"]
        rows = [("A", "d0", 1000, 1000), ("A", "d1", 1000, 1000)]
        ds = dataset(sessions, rows, [core.Event("A", "d1", False, False, "halt", "n", True)])
        book = core.Book(Decimal("1000"))
        book.add("A", 100, "d0")
        locks = core.held_locks(book, ds, "d1")
        self.assertEqual(len(locks), 1)


class SuspensionFilterTests(unittest.TestCase):
    def test_full_day_suspension_is_excluded_from_ranking_even_with_a_price(self):
        sessions = ["d0", "d1"]
        rows = [("A", "d0", 1000, 1000), ("B", "d0", 1000, 1000),
                ("A", "d1", 1000, 1000), ("B", "d1", 1000, 1000)]
        ds = dataset(sessions, rows, [core.Event("A", "d1", False, False, "halt", "n",
                                                 True, "session_open", True)])
        ranking = core.rank(ds.signal.get("d0", {}), ds.signal.get("d1", {}))
        self.assertIn("A", ranking)
        kept = re.filter_ranking(ds, "d1", ranking)
        self.assertNotIn("A", kept)
        self.assertIn("B", kept)


if __name__ == "__main__":
    unittest.main(verbosity=2)
