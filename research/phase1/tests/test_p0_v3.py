"""v3: view isolation, retry after a skip, locks preserved on early returns."""

from __future__ import annotations

import unittest
from decimal import Decimal

import core
import strategy
from dataview import LookaheadError, build_view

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


class ViewIsolationTests(unittest.TestCase):
    def test_future_session_is_unreachable(self):
        sessions = ["d0", "d1", "d2"]
        ds = dataset(sessions, [(s, d, 1000, 1000) for s in ("A",) for d in sessions])
        view = build_view(ds, 0)
        with self.assertRaises(LookaheadError):
            view.signal_price("d1", "A")
        with self.assertRaises(LookaheadError):
            view.raw_close("d2", "A")

    def test_nested_mapping_cannot_be_mutated(self):
        sessions = ["d0", "d1"]
        ds = dataset(sessions, [(s, d, 1000, 1000) for s in ("A",) for d in sessions])
        view = build_view(ds, 1)
        with self.assertRaises(TypeError):
            view._signal["d1"]["A"] = 1
        with self.assertRaises(AttributeError):
            view.sessions = ("x",)


class RetryAfterSkipTests(unittest.TestCase):
    def test_skipped_target_is_retried_at_the_next_open(self):
        sessions = ["d0", "d1", "d2", "d3"]
        rows = [(s, d, 1000, 1000) for s in ("A", "B") for d in sessions]
        # A blocked on d2 only; rank 1 stays A
        ds = dataset(sessions, rows, [core.Event("A", "d2", False, False, "halt", "notice", True)])
        book = core.Book(Decimal("100000"))
        pending, active = strategy.decide(build_view(ds, 1), book.snapshot(), None, Decimal("20000"))
        first = core.execute(book, pending, "d2", ds, "atomic_skip", RATE, Decimal("20000"))
        self.assertEqual(first["status"], "SKIPPED")
        pending2, _ = strategy.decide(build_view(ds, 2), book.snapshot(), active, Decimal("20000"))
        self.assertIsNotNone(pending2, "an unmet target must be re-issued, not dropped")
        second = core.execute(book, pending2, "d3", ds, "atomic_skip", RATE, Decimal("20000"))
        self.assertEqual(second["status"], "EXECUTED")


class EarlyReturnLockTests(unittest.TestCase):
    def test_atomic_skip_keeps_the_real_locks(self):
        sessions = ["d0", "d1"]
        rows = [("A", "d0", 1000, 1000), ("B", "d0", 1000, 1000),
                ("B", "d1", 1000, 1000)]
        ds = dataset(sessions, rows, [core.Event("A", "d1", False, False, "halt", "n", True,
                                                 "session_open", True)])
        book = core.Book(Decimal("1000"))
        book.add("A", 100, "d0")
        record = core.execute(book, {}, "d1", ds, "atomic_skip", RATE, Decimal("1000"))
        self.assertEqual(record["status"], "SKIPPED")
        self.assertEqual([l["symbol"] for l in record["locked"]], ["A"])
        self.assertEqual(record["trades"], [])

    def test_no_target_still_reports_locks(self):
        sessions = ["d0", "d1"]
        rows = [("A", "d0", 1000, 1000), ("A", "d1", 1000, 1000)]
        ds = dataset(sessions, rows, [core.Event("A", "d1", False, False, "halt", "n", True)])
        book = core.Book(Decimal("1000"))
        book.add("A", 100, "d0")
        record = core.execute(book, None, "d1", ds, "atomic_skip", RATE, Decimal("1000"))
        self.assertEqual(record["status"], "NO_TARGET")
        self.assertEqual([l["symbol"] for l in record["locked"]], ["A"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
