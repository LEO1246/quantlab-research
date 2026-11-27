"""v7: six re-review items, exercised through the real entry points."""

from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import core
import research_entry as app
import strategy

WORK = Path(__file__).resolve().parent
D = Decimal
DATES = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"]


def save(path: Path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


def dataset(sessions, rows, events=()):
    execution, opens = {s: {} for s in sessions}, {s: {} for s in sessions}
    for symbol, session, open_milli, close_milli in rows:
        execution[session][symbol] = close_milli
        opens[session][symbol] = open_milli
    track = core.Track("t", "raw", "synthetic", "v1", "close")
    ev = {(e.symbol, e.session): e for e in events}
    return core.Dataset(sessions, execution, execution, track, track, opens, ev,
                        "assumed_open", tuple(sorted({r[0] for r in rows})))


def config(folder, dates=DATES, price=1000, budget="1000", rows=None):
    data = folder / "data.json"
    payload = rows if rows is not None else [
        {"symbol": s, "session": d, "open_milli": price, "close_milli": price}
        for d in dates for s in ("A", "B")]
    save(data, {"sessions": dates, "rows": payload})
    track = {"name": "t", "kind": "raw", "source": "synthetic",
             "snapshot_version": "v1", "available_at": "close"}
    cfg = {"schema": app.SCHEMA_VERSION, "symbols": ["A", "B"], "mode": "atomic_skip",
           "initial_cash": "10000", "position_budget": budget, "fee_rate": "0.0003",
           "default_direction_state": "assumed_open",
           "tracks": {"execution": track, "signal": dict(track)},
           "window": {"first": dates[0], "last": dates[-1]},
           "data": {"kind": "json", "path": str(data)},
           "expected": {"data_sha256": app.sha256_file(data)}, "events": []}
    return cfg


class TargetGuardTests(unittest.TestCase):
    def test_every_illegal_target_raises_p0_and_leaves_the_book(self):
        sessions = DATES[:2]
        rows = [(s, d, 1000, 1000) for s in ("A", "B") for d in sessions]
        ds = dataset(sessions, rows)
        book = core.Book(D("1000"))
        for target in (["A"], {"ZZ": 100}, {"A": True}, {"A": 0.5}, {"A": -100}, {"A": 101}):
            with self.assertRaises(core.P0):
                core.execute(book, target, sessions[1], ds, "per_symbol", D("0"), D("1000"))
        self.assertEqual(book.cash, D("1000"))
        record = core.execute(book, {"A": 100}, sessions[1], ds, "per_symbol", D("0"), D("1000"))
        self.assertEqual(record["status"], "EXECUTED")
        self.assertEqual(book.cash, D("900"))


class ViewBlockTests(unittest.TestCase):
    def test_full_day_block_with_bars_is_not_selected_by_simulate(self):
        sessions = ["2025-01-02", "2025-01-03", "2025-01-06"]
        rows = [("A", "2025-01-02", 1000, 1000), ("A", "2025-01-03", 1000, 2000),
                ("A", "2025-01-06", 1000, 2000), ("B", "2025-01-02", 1000, 1000),
                ("B", "2025-01-03", 1000, 1000), ("B", "2025-01-06", 1000, 1000)]
        ds = dataset(sessions, rows, [core.Event("A", "2025-01-03", False, False,
                                                 "halt", "synthetic")])
        cfg = {"mode": "atomic_skip", "position_budget": "1000", "fee_rate": "0.0003",
               "initial_cash": "10000", "symbols": ["A", "B"]}
        result = app.simulate(cfg, ds)["days"]
        # A would win on price (1000 -> 2000) but is fully blocked that day
        self.assertEqual([t["symbol"] for t in result[2]["execution"]["trades"]], ["B"])


class StuckSellTests(unittest.TestCase):
    def test_missing_open_sell_keeps_its_occupancy(self):
        sessions = DATES[:2]
        rows = [("A", sessions[0], 1000, 1000), ("B", sessions[0], 1000, 1000),
                ("B", sessions[1], 1000, 1000)]          # A has no bar on the second day
        ds = dataset(sessions, rows)
        book = core.Book(D("1000"))
        book.add("A", 100, sessions[0])
        record = core.execute(book, {"A": 0, "B": 100}, sessions[1], ds, "per_symbol", D(0), D("150"))
        self.assertEqual(record["trades"], [])
        self.assertEqual(record["rejected_buys"][0]["reason"], "BUDGET_EXCEEDED")
        self.assertEqual(book.snapshot(), {"A": 100})
        self.assertEqual(book.cash, D("1000"))

        generous = core.Book(D("1000"))
        generous.add("A", 100, sessions[0])
        record2 = core.execute(generous, {"A": 0, "B": 100}, sessions[1], ds, "per_symbol", D(0), D("200"))
        self.assertEqual(len(record2["trades"]), 1)
        self.assertEqual(record2["trades"][0]["symbol"], "B")

    def test_duplicate_locks_are_counted_once(self):
        sessions = DATES[:2]
        rows = [("A", sessions[0], 1000, 1000), ("A", sessions[1], 1000, 1000)]
        ds = dataset(sessions, rows, [core.Event("A", sessions[1], False, False, "halt", "n")])
        book = core.Book(D("1000"))
        book.add("A", 100, sessions[0])
        lock = {"symbol": "A", "side": "SELL", "reason": "halt"}
        self.assertEqual(core.locked_exposure(book, ds, sessions[1], [lock, dict(lock)]), D("100"))


class BenchmarkOccupancyTests(unittest.TestCase):
    def test_zero_shares_is_an_explicit_omission(self):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            cfg = config(root, budget="99.99", price=1000)
            path = root / "config.json"
            save(path, cfg)
            result = app.run(path, root / "out")
            self.assertEqual(result["results"]["omitted_benchmarks"]["hold_A"], "ZERO_SHARES")
            self.assertFalse(any(t for plan in result["results"].values()
                                 if isinstance(plan, dict)
                                 for day in plan.get("days", [])
                                 for t in day["execution"]["trades"]
                                 if t["qty"] == 0))


class StructuralErrorTests(unittest.TestCase):
    def _reject(self, mutate):
        with tempfile.TemporaryDirectory(dir=WORK) as tmp:
            root = Path(tmp)
            cfg = config(root)
            mutate(cfg, root)
            path = root / "config.json"
            save(path, cfg)
            out = root / "out"
            with self.assertRaises(app.ConfigError):
                app.run(path, out)
            receipt = json.loads((out / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "rejected")
            self.assertFalse((out / "ledger.json").exists())
            self.assertFalse((out / "report.md").exists())

    def test_nested_list_symbol(self):
        self._reject(lambda cfg, root: cfg.update({"symbols": [["A"]]}))

    def test_track_missing_field(self):
        self._reject(lambda cfg, root: cfg["tracks"]["signal"].pop("source"))

    def test_events_null(self):
        self._reject(lambda cfg, root: cfg.update({"events": None}))

    def test_row_missing_key(self):
        def mutate(cfg, root):
            data = root / "data.json"
            save(data, {"sessions": DATES, "rows": [
                {"symbol": "A", "session": DATES[0], "open_milli": 1000}]})
            cfg["expected"]["data_sha256"] = app.sha256_file(data)
        self._reject(mutate)


class FullFlowTests(unittest.TestCase):
    def test_sell_blocked_then_resumed_next_open(self):
        sessions = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"]
        # A wins the first decision (rises d0->d1), B wins the second (rises d1->d2);
        # A is blocked on d3 so the switch is refused and retried at d4.
        prices = {"2025-01-02": (1000, 1000), "2025-01-03": (1000, 1500),
                  "2025-01-06": (1500, 1500), "2025-01-07": (1500, 1500),
                  "2025-01-08": (1500, 1500)}
        b_prices = {"2025-01-02": (1000, 1000), "2025-01-03": (1000, 1000),
                    "2025-01-06": (1000, 1500), "2025-01-07": (1500, 1500),
                    "2025-01-08": (1500, 1500)}
        rows = []
        for s, table in (("A", prices), ("B", b_prices)):
            for d, (o, c) in table.items():
                rows.append((s, d, o, c))
        ds = dataset(sessions, rows, [core.Event("A", "2025-01-07", False, False, "halt", "synthetic")])
        cfg = {"mode": "atomic_skip", "position_budget": "1000", "fee_rate": "0.0003",
               "initial_cash": "100000", "symbols": ["A", "B"]}
        days = app.simulate(cfg, ds)["days"]
        statuses = [(d["session"], d["execution"]["status"]) for d in days]
        self.assertIn(("2025-01-07", "SKIPPED"), statuses)
        last = days[-1]["execution"]["trades"]
        self.assertEqual({t["symbol"] for t in last}, {"A", "B"})
        self.assertEqual(days[-1]["positions"]["B"], 600)

    def test_two_buys_share_scarce_cash_by_code_order(self):
        sessions = ["2025-01-02", "2025-01-03"]
        rows = [(s, d, 1000, 1000) for s in ("A", "B") for d in sessions]
        ds = dataset(sessions, rows)
        book = core.Book(D("150"))
        first = core.execute(book, {"A": 100, "B": 100}, sessions[1], ds, "per_symbol", D(0), D("1000"))
        self.assertEqual([t["symbol"] for t in first["trades"]], ["A"])
        self.assertEqual(book.cash, D("50"))
        self.assertEqual(first["rejected_buys"][0]["symbol"], "B")

        other = core.Book(D("150"))
        second = core.execute(other, {"B": 100, "A": 100}, sessions[1], ds, "per_symbol", D(0), D("1000"))
        self.assertEqual(second["trades"], first["trades"])
        self.assertEqual(other.cash, book.cash)

    def test_future_perturbation_keeps_prior_ledger(self):
        sessions = ["2025-01-02", "2025-01-03", "2025-01-06"]
        base_rows = [(s, d, 1000, 1000) for s in ("A", "B") for d in sessions]
        cfg = {"mode": "atomic_skip", "position_budget": "1000", "fee_rate": "0.0003",
               "initial_cash": "100000", "symbols": ["A", "B"]}
        a = app.simulate(cfg, dataset(sessions, base_rows))["days"]
        mutated = [r for r in base_rows if r[1] != sessions[2]] + [
            (s, sessions[2], 1, 99999) for s in ("A", "B")]
        b = app.simulate(cfg, dataset(sessions, mutated))["days"]
        self.assertEqual(a[:2], b[:2])


if __name__ == "__main__":
    unittest.main(verbosity=2)
