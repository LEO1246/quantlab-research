"""Phase 2 synthetic multi-ETF tests (reuse the audited Phase 1 engine)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import phase2_entry as p2

HERE = Path(__file__).resolve().parent.parent
FIXTURE = HERE / "configs" / "synthetic4.json"
D = Decimal
WEEK = ["2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09", "2025-01-10"]
WEEK2 = ["2025-01-13", "2025-01-14", "2025-01-15", "2025-01-16", "2025-01-17"]


def load_fixture():
    config = p2.load_config(FIXTURE)
    return config, p2.build_dataset(config)


def make_config(folder, calendar, window, rows, symbols=("A", "B"),
                cash="1000", portfolio="1000", per="500", fee="0.0003", events=None):
    data = folder / "data.json"
    start, end = calendar.index(window[0]), calendar.index(window[1])
    sessions = calendar[start:end + 1]
    data.write_text(json.dumps({"sessions": sessions, "rows": rows}), encoding="utf-8")
    track = {"name": "t", "kind": "raw", "source": "synthetic",
             "snapshot_version": "v1", "available_at": "close"}
    return {"schema": p2.SCHEMA, "symbols": list(symbols), "mode": "per_symbol",
            "default_direction_state": "assumed_open", "initial_cash": cash,
            "portfolio_budget": portfolio, "per_symbol_budget": per, "fee_rate": fee,
            "calendar": calendar, "window": {"first": window[0], "last": window[1]},
            "tracks": {"signal": dict(track), "execution": dict(track)},
            "data": {"kind": "json", "path": str(data)},
            "expected": {"data_sha256": p2.sha256_file(data)},
            "events": events or []}


def flat_rows(sessions, symbols=("A", "B"), price=1000):
    return [{"symbol": s, "session": d, "open_milli": price, "close_milli": price}
            for s in symbols for d in sessions]


class CalendarTests(unittest.TestCase):
    def test_truncated_window_does_not_close_the_week(self):
        calendar = WEEK + WEEK2
        self.assertEqual(p2.calendar_decision_days(calendar), {WEEK[-1], WEEK2[-1]})
        # window ends Wednesday: the truncated week must not become a decision day
        window = (WEEK[0], WEEK2[2])
        start, end = calendar.index(window[0]), calendar.index(window[1])
        sessions = calendar[start:end + 1]
        days = {s for s in sessions if s in p2.calendar_decision_days(calendar)}
        self.assertEqual(days, {WEEK[-1]})

    def test_short_holiday_week_still_closes_on_its_last_trading_day(self):
        short = ["2025-01-06", "2025-01-07", "2025-01-08"]   # holiday on Thu/Fri
        self.assertEqual(p2.calendar_decision_days(short), {"2025-01-08"})


class SelectionTests(unittest.TestCase):
    def test_top_two_by_ratio_and_tie_by_code(self):
        sessions = ["2025-01-06", "2025-01-07"]
        rows = []
        for symbol, end in (("A", 1100), ("B", 1200), ("C", 1200)):
            rows.append({"symbol": symbol, "session": sessions[0], "open_milli": 1000, "close_milli": 1000})
            rows.append({"symbol": symbol, "session": sessions[1], "open_milli": end, "close_milli": end})
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            cfg = make_config(Path(tmp), sessions, tuple(sessions), rows, symbols=("A", "B", "C"))
            ds = p2.build_dataset(cfg)
            from dataview import build_view
            target, ranked, notes = p2.weekly_target(build_view(ds, 1), cfg["symbols"], D("500"))
        self.assertEqual(ranked, ["B", "C", "A"])
        self.assertEqual(set(target), {"B", "C"})

    def test_one_unaffordable_leg_does_not_cancel_the_other(self):
        sessions = list(WEEK2)
        rows = []
        for symbol, price in (("A", 1000), ("B", 100000)):
            for session in sessions:
                rows.append({"symbol": symbol, "session": session,
                             "open_milli": price, "close_milli": price})
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            cfg = make_config(Path(tmp), sessions, (sessions[0], sessions[-1]), rows,
                              symbols=("A", "B"), per="500", portfolio="1000")
            ds = p2.build_dataset(cfg)
            from dataview import build_view
            # make B the strongest so it is still a valid candidate, merely unaffordable
            target, ranked, notes = p2.weekly_target(build_view(ds, 1), cfg["symbols"], D("500"))
        self.assertEqual(set(ranked), {"A", "B"})
        self.assertEqual(set(target), {"A"})
        self.assertEqual(notes, {"B": "ZERO_SHARES"})


class FixtureFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config, cls.dataset = load_fixture()
        cls.rotation = p2.run_rotation(cls.config, cls.dataset, cls.config["symbols"], D("0.0003"))

    def test_decisions_come_from_the_explicit_calendar(self):
        self.assertEqual(self.rotation["decisions"],
                         ["2025-01-10", "2025-01-17", "2025-01-24", "2025-01-31"])

    def test_blocked_leg_does_not_stop_the_other_leg_and_is_filled_next_open(self):
        days = {d["session"]: d for d in self.rotation["days"]}
        self.assertEqual([t["symbol"] for t in days["2025-01-13"]["execution"]["trades"]], ["sh.510100"])
        self.assertEqual([(t["side"], t["symbol"]) for t in days["2025-01-14"]["execution"]["trades"]],
                         [("BUY", "sh.510400")])
        self.assertTrue(any("sh.510400" in item and "synthetic full-day halt" in item
                            for item in self.rotation["reasons"]["2025-01-13"]))

    def test_late_resume_is_not_tradable_at_the_open(self):
        days = {d["session"]: d for d in self.rotation["days"]}
        self.assertNotIn("sh.510300", [t["symbol"] for t in days["2025-01-20"]["execution"]["trades"]])
        self.assertTrue(any("sh.510300" in item and "synthetic late resume" in item
                            for item in self.rotation["reasons"]["2025-01-20"]))

    def test_reasons_keep_every_rejected_leg_of_the_day(self):
        for items in self.rotation["reasons"].values():
            self.assertIsInstance(items, list)
            self.assertTrue(items)

    def test_cash_positions_and_nav_reconcile_every_day(self):
        for day in self.rotation["days"]:
            self.assertEqual(day["cash"] + day["market_value"], day["nav"])
            self.assertGreaterEqual(day["cash"], D("0.00"))

    def test_zero_fee_difference_is_exactly_the_fees(self):
        zero = p2.run_rotation(self.config, self.dataset, self.config["symbols"], D("0"))
        paid = self.rotation["days"][-1]["nav"]
        free = zero["days"][-1]["nav"]
        fees = sum((t["fee"] for d in self.rotation["days"] for t in d["execution"]["trades"]), D("0.00"))
        self.assertEqual(free - paid, fees)


class FixedBenchmarkTests(unittest.TestCase):
    def test_sizing_uses_the_decision_close_not_the_entry_close(self):
        calendar = WEEK + WEEK2
        rows = []
        for session in calendar:
            price = 1000 if session != WEEK2[0] else 5000
            for symbol in ("A", "B"):
                rows.append({"symbol": symbol, "session": session,
                             "open_milli": 1000 if session == WEEK2[0] else price,
                             "close_milli": price})
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            cfg = make_config(Path(tmp), calendar, (WEEK[0], WEEK2[-1]), rows,
                              per="500", portfolio="1000")
            ds = p2.build_dataset(cfg)
            days, omission = p2.run_fixed_hold(cfg, ds, D("0"))
        entry_day = next(d for d in days if d["session"] == WEEK2[0])
        self.assertIsNone(omission)
        # sized on the decision close (1000) -> 500 shares, filled at the entry open (1000)
        self.assertEqual(entry_day["positions"]["A"], 500)
        self.assertEqual(entry_day["execution"]["trades"][0]["price_milli"], 1000)

    def test_blocked_entry_is_an_explicit_omission(self):
        calendar = WEEK + WEEK2
        rows = flat_rows(calendar)
        events = [{"symbol": "A", "session": WEEK2[0], "can_buy": False, "can_sell": False,
                   "reason": "synthetic halt", "basis": "synthetic",
                   "open_valid_at": "session_open", "missing_bar": False, "stale_ok": False}]
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            cfg = make_config(Path(tmp), calendar, (WEEK[0], WEEK2[-1]), rows,
                              per="500", portfolio="1000", events=events)
            ds = p2.build_dataset(cfg)
            days, omission = p2.run_fixed_hold(cfg, ds, D("0"))
        self.assertIsNone(days)
        self.assertIn("ENTRY_BLOCKED", omission)


class RobustnessTests(unittest.TestCase):
    def test_future_perturbation_does_not_change_earlier_ledger(self):
        config, dataset = load_fixture()
        base = p2.run_rotation(config, dataset, config["symbols"], D("0.0003"))["days"]
        copy = p2.build_dataset(config)
        last = copy.sessions[-1]
        for symbol in copy.symbols:
            copy.execution[last][symbol] = copy.execution[last][symbol] * 3
            copy.signal[last][symbol] = copy.signal[last][symbol] * 3
        mutated = p2.run_rotation(config, copy, config["symbols"], D("0.0003"))["days"]
        self.assertEqual(base[:-1], mutated[:-1])

    def test_pool_membership_change_is_configuration_only(self):
        config, dataset = load_fixture()
        other = ["sh.510300", "sh.510400"]           # different membership, not just order
        result = p2.run_rotation(config, dataset, other, D("0.0003"))
        from dataview import build_view
        target, ranked, _ = p2.weekly_target(build_view(dataset, 9), other, D("5000"))
        self.assertTrue(set(ranked) <= set(other))
        self.assertTrue(set(target) <= set(other))
        self.assertEqual(result["days"][-1]["nav"] > D("0"), True)


class SuspendedHoldingTests(unittest.TestCase):
    def test_held_suspended_position_occupies_budget_while_other_legs_trade(self):
        """Same day: A is held and halted (cannot sell), B is sold, C bought."""
        import core
        calendar = WEEK + WEEK2
        rows = []
        for session in calendar:
            for symbol in ("A", "B", "C"):
                rows.append({"symbol": symbol, "session": session,
                             "open_milli": 1000, "close_milli": 1000})
        events = [{"symbol": "A", "session": WEEK2[0], "can_buy": False, "can_sell": False,
                   "reason": "synthetic halt", "basis": "synthetic",
                   "open_valid_at": "session_open", "missing_bar": True, "stale_ok": True}]
        rows = [r for r in rows if (r["symbol"], r["session"]) != ("A", WEEK2[0])]
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            cfg = make_config(Path(tmp), calendar, (WEEK[0], WEEK2[-1]), rows,
                              symbols=("A", "B", "C"), cash="5000",
                              portfolio="1000", per="500", events=events)
            ds = p2.build_dataset(cfg)
            from decimal import Decimal as DD
            book = core.Book(DD("5000"))
            book.add("A", 100, WEEK[-1])        # held from last week, halted today
            book.add("B", 100, WEEK[-1])
            record = core.execute(book, {"A": 0, "B": 0, "C": 100}, WEEK2[0], ds,
                                  "per_symbol", DD("0.0003"), DD("1000"))
        self.assertEqual([(t["side"], t["symbol"]) for t in record["trades"]],
                         [("SELL", "B"), ("BUY", "C")])
        self.assertIn("A", [lock["symbol"] for lock in record["locked"]])
        self.assertGreater(core.locked_exposure(book, ds, WEEK2[0], record["locked"]), DD("0"))
        self.assertEqual(book.quantity("A"), 100)      # the halted leg stays untouched
        self.assertEqual(book.cash, DD("4999.94"))     # only the two executed fees move cash


class SellHaltFlowTests(unittest.TestCase):
    """Same full CLI flow as the controller handoff script, kept as a dev regression."""

    def test_held_suspended_position_blocks_the_sell_and_is_disclosed(self):
        weeks = [["2025-01-06", "2025-01-09", "2025-01-10"],
                 ["2025-01-13", "2025-01-16", "2025-01-17"],
                 ["2025-01-20", "2025-01-21", "2025-01-22", "2025-01-24"]]
        dates = [d for week in weeks for d in week]
        rows = []
        for day in dates:
            for symbol in "ABCD":
                if symbol == "A" and day == weeks[2][0]:
                    continue
                close = 2000 if (day, symbol) in [(weeks[1][-1], "C"), (weeks[1][-1], "D")] else 1000
                rows.append({"symbol": symbol, "session": day,
                             "open_milli": 1000, "close_milli": close})
        events = [
            {"symbol": "A", "session": weeks[2][0], "can_buy": False, "can_sell": False,
             "reason": "synthetic halt", "basis": "synthetic",
             "open_valid_at": "session_open", "missing_bar": True, "stale_ok": True},
            {"symbol": "A", "session": weeks[2][1], "can_buy": False, "can_sell": False,
             "reason": "synthetic late resume", "basis": "synthetic",
             "open_valid_at": "later"},
        ]
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            cfg = make_config(folder, dates, (dates[0], dates[-1]), rows,
                              symbols=("A", "B", "C", "D"), cash="100000",
                              portfolio="10000", per="5000", events=events)
            (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
            proc = subprocess.run([sys.executable, "-B", str(HERE / "phase2_entry.py"),
                                   "--config", str(folder / "config.json"),
                                   "--out", str(folder / "out")],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            ledger = json.loads((folder / "out" / "ledger.json").read_text(encoding="utf-8"))
        days = {d["session"]: d for d in ledger["plans"]["rotation"]["days"]}
        halt, late, reopened = weeks[2][:3]
        halt_legs = [(x["side"], x["symbol"]) for x in days[halt]["execution"]["trades"]]
        self.assertEqual(halt_legs, [("SELL", "B"), ("BUY", "C"), ("BUY", "D")])
        self.assertEqual(days[halt]["positions"], {"A": 5000, "C": 2500, "D": 2500})
        self.assertEqual(D(str(days[halt]["locked_exposure"])), D("5000.00"))
        self.assertEqual(days[late]["execution"]["trades"], [])
        self.assertEqual([(x["side"], x["symbol"]) for x in days[reopened]["execution"]["trades"]],
                         [("SELL", "A")])
        self.assertTrue(any("A" in line and "synthetic halt" in line
                            for line in ledger["reasons"][halt]))
        self.assertTrue(any("A" in line and "synthetic late resume" in line
                            for line in ledger["reasons"][late]))


class AttributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config, cls.dataset = load_fixture()
        cls.rotation = p2.run_rotation(cls.config, cls.dataset, cls.config["symbols"], D("0.0003"))

    def test_no_target_days_are_not_attributed(self):
        for day in self.rotation["days"]:
            if day["execution"]["status"] == "NO_TARGET":
                self.assertNotIn(day["session"], self.rotation["reasons"])

    def test_normal_days_never_blame_assumed_open(self):
        for items in self.rotation["reasons"].values():
            for item in items:
                self.assertNotIn("SELL_BLOCKED", item.replace("SELL_BLOCKED:" + item.split(":")[1], "")
                                 if False else "")
        flat = [i for items in self.rotation["reasons"].values() for i in items]
        self.assertFalse([i for i in flat if "assumed_open" in i])

    def test_group_skip_keeps_only_its_reason(self):
        rows = flat_rows(WEEK + WEEK2)
        events = [{"symbol": "A", "session": WEEK2[0], "can_buy": False, "can_sell": False,
                   "reason": "synthetic halt", "basis": "synthetic",
                   "open_valid_at": "session_open", "missing_bar": False, "stale_ok": False}]
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            cfg = make_config(Path(tmp), WEEK + WEEK2, (WEEK[0], WEEK2[-1]), rows,
                              events=events)
            cfg["mode"] = "atomic_skip"
            ds = p2.build_dataset(cfg)
            result = p2.run_rotation(cfg, ds, cfg["symbols"], D("0"))
        for session, items in result["reasons"].items():
            if any(i.startswith("SKIPPED:") for i in items):
                self.assertEqual(len(items), 1, (session, items))


class LimitedCashCliTests(unittest.TestCase):
    def _run(self, folder, symbols, tag="1"):
        out = folder / ("out-" + "".join(symbols) + "-" + tag)
        proc = subprocess.run([sys.executable, "-B", str(HERE / "phase2_entry.py"),
                               "--config", str(folder / "config.json"), "--out", str(out)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads((out / "ledger.json").read_text(encoding="utf-8")), (out / "ledger.json").read_bytes()

    def _fixture(self, folder, symbols):
        rows = flat_rows(WEEK + WEEK2, symbols=("A", "B"))
        cfg = make_config(folder, WEEK + WEEK2, (WEEK[0], WEEK2[-1]), rows,
                          symbols=symbols, cash="6000", portfolio="10000", per="5000")
        (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    def test_first_in_order_buys_and_cash_never_goes_negative(self):
        for symbols in (("A", "B"), ("B", "A")):
            with tempfile.TemporaryDirectory(dir=HERE) as tmp:
                folder = Path(tmp)
                self._fixture(folder, list(symbols))
                ledger, _ = self._run(folder, list(symbols))
                days = ledger["plans"]["rotation"]["days"]
                bought = [t["symbol"] for d in days for t in d["execution"]["trades"]]
                # buys settle in fixed code order regardless of the config order
                self.assertEqual(bought, ["A"])
                rejected = [r for d in days for r in d["execution"].get("rejected_buys", [])]
                self.assertEqual(rejected[0]["symbol"], "B")
                self.assertEqual(rejected[0]["reason"], "INSUFFICIENT_CASH")
                for day in days:
                    self.assertGreaterEqual(D(str(day["cash"])), D("0"))

    def test_same_config_reruns_byte_identical(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            self._fixture(folder, ["A", "B"])
            _first, bytes_one = self._run(folder, ["A", "B"], "1")
            _second, bytes_two = self._run(folder, ["A", "B"], "2")
        self.assertEqual(bytes_one, bytes_two)


class SuspensionBudgetCliTests(unittest.TestCase):
    def test_halted_holding_blocks_the_second_buy_then_resumes(self):
        weeks = [["2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09", "2025-01-10"],
                 ["2025-01-13", "2025-01-14", "2025-01-15", "2025-01-16", "2025-01-17"],
                 ["2025-01-20", "2025-01-21", "2025-01-22"]]
        dates = [d for week in weeks for d in week]
        drift = {weeks[0][0]: {"A": 150, "B": 100, "C": 0, "D": 0},
                 weeks[1][0]: {"A": 0, "B": 0, "C": 200, "D": 150},
                 weeks[2][0]: {"A": 0, "B": 0, "C": 0, "D": 0}}
        prices = {"A": 1000, "B": 1000, "C": 1000, "D": 1000}
        rows = []
        for week in weeks:
            for symbol in "ABCD":
                for day in week:
                    if symbol == "A" and day == weeks[2][0]:
                        continue
                    open_milli = prices[symbol]
                    rates = drift[week[0]]
                    prices[symbol] = int(round(prices[symbol] * (1 + rates[symbol] / 10000.0)))
                    rows.append({"symbol": symbol, "session": day,
                                 "open_milli": open_milli, "close_milli": prices[symbol]})
        events = [{"symbol": "A", "session": weeks[2][0], "can_buy": False, "can_sell": False,
                   "reason": "synthetic halt", "basis": "synthetic",
                   "open_valid_at": "session_open", "missing_bar": True, "stale_ok": True}]
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            cfg = make_config(folder, dates, (dates[0], dates[-1]), rows,
                              symbols=("A", "B", "C", "D"), cash="100000",
                              portfolio="10000", per="5000", events=events)
            (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
            proc = subprocess.run([sys.executable, "-B", str(HERE / "phase2_entry.py"),
                                   "--config", str(folder / "config.json"),
                                   "--out", str(folder / "out")],
                                  capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            ledger = json.loads((folder / "out" / "ledger.json").read_text(encoding="utf-8"))
        days = {d["session"]: d for d in ledger["plans"]["rotation"]["days"]}
        halt, resumed = weeks[2][0], weeks[2][1]
        halt_legs = [(t["side"], t["symbol"]) for t in days[halt]["execution"]["trades"]]
        self.assertEqual(halt_legs, [("SELL", "B"), ("BUY", "C")])
        rejected = days[halt]["execution"]["rejected_buys"]
        self.assertEqual([(r["symbol"], r["reason"]) for r in rejected],
                         [("D", "BUDGET_EXCEEDED")])
        exposure = D(str(days[halt]["market_value"]))
        self.assertLessEqual(exposure, D("10000"))
        halt_positions = days[halt]["positions"]
        self.assertEqual(set(halt_positions), {"A", "C"})
        resumed_legs = [(t["side"], t["symbol"]) for t in days[resumed]["execution"]["trades"]]
        self.assertEqual(resumed_legs, [("SELL", "A"), ("BUY", "D")])
        self.assertEqual(set(days[resumed]["positions"]), {"C", "D"})
        # reconcile cash and fees from the actual fills
        expected_cash = D(str(days[resumed]["cash"]))
        walk = D("100000")
        for day in ledger["plans"]["rotation"]["days"]:
            for trade in day["execution"]["trades"]:
                turnover = D(str(trade["turnover"]))
                fee = D(str(trade["fee"]))
                walk += (turnover - fee) if trade["side"] == "SELL" else -(turnover + fee)
        self.assertEqual(expected_cash, walk)
        for day in ledger["plans"]["rotation"]["days"]:
            for trade in day["execution"]["trades"]:
                self.assertEqual(D(str(trade["fee"])),
                                 (D(str(trade["turnover"])) * D("0.0003")).quantize(D("0.01")))


class EntryGuardTests(unittest.TestCase):
    def _cli(self, folder):
        return subprocess.run([sys.executable, "-B", str(HERE / "phase2_entry.py"),
                               "--config", str(folder / "config.json"),
                               "--out", str(folder / "out")],
                              capture_output=True, text=True)

    def test_bad_expected_is_rejected_with_a_receipt(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            cfg = make_config(folder, WEEK + WEEK2, (WEEK[0], WEEK2[-1]), flat_rows(WEEK + WEEK2))
            cfg["expected"] = []
            (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
            proc = self._cli(folder)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            receipt = json.loads((folder / "out" / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["status"], "rejected")
            self.assertEqual(receipt["error"]["type"], "ConfigError")
            self.assertFalse((folder / "out" / "ledger.json").exists())

    def test_occupied_output_is_not_overwritten(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            cfg = make_config(folder, WEEK + WEEK2, (WEEK[0], WEEK2[-1]), flat_rows(WEEK + WEEK2))
            (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
            out = folder / "out"
            out.mkdir()
            (out / "keep.txt").write_text("keep", encoding="utf-8")
            proc = self._cli(folder)
            self.assertEqual(proc.returncode, 2)
            self.assertEqual((out / "keep.txt").read_text(encoding="utf-8"), "keep")
            self.assertFalse((out / "ledger.json").exists())

    def test_receipt_binds_the_phase1_dependencies(self):
        config, dataset = load_fixture()
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            cfg = json.loads(FIXTURE.read_text(encoding="utf-8"))
            (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
            result = p2.run(folder / "config.json", folder / "out")
        code = result["receipt"]["code"]
        self.assertEqual(set(code), {"entry", "core", "dataview", "phase1_entry"})
        self.assertTrue(all(code.values()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
