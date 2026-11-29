"""Synthetic tests for the evidence upgrade prototype (contract first package)."""

from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

import contracts
import evidence
import ledger
import run_synthetic

HERE = Path(__file__).resolve().parent.parent
PHASE1 = HERE.parent / "phase1"
D = Decimal

QUOTE = {"bid": "10.00", "ask": "10.00", "source": "synthetic",
         "as_of": "2025-01-10T09:30:00+08:00", "evidence_id": "q-open"}
RULE = {"upper": "11.00", "lower": "9.00", "rule_id": "mainboard-10pct",
        "rule_version": "v1", "source": "exchange",
        "as_of": "2025-01-10T09:15:00+08:00", "evidence_id": "limit-1"}


def dividend(**over):
    base = dict(event_id="div-1", symbol="SYN.A", kind="cash_dividend",
                announced_at="2025-01-02T09:00:00+08:00",
                available_at="2025-01-02T09:30:00+08:00",
                effective_at="2025-01-08", record_date="2025-01-07",
                pay_date="2025-01-10", cash_per_share="1.00", currency="CNY",
                rounding="exact", adjust_factor="0.90", source="synthetic",
                evidence_id="ev-1")
    base.update(over)
    return evidence.CorporateAction(**base)


def split(**over):
    base = dict(event_id="split-1", symbol="SYN.A", kind="split",
                announced_at="2025-01-09T09:00:00+08:00",
                available_at="2025-01-09T09:30:00+08:00",
                effective_at="2025-01-10", record_date=None, pay_date=None,
                ratio_num=2, ratio_den=1, rounding="floor", source="synthetic",
                evidence_id="ev-2")
    base.update(over)
    return evidence.CorporateAction(**base)


class PitSignalTests(unittest.TestCase):
    def test_announced_but_not_effective_never_adjusts_earlier_points(self):
        dates = {"2025-01-06": "10", "2025-01-07": "10", "2025-01-08": "9"}
        book = evidence.EvidenceBook().add(dividend())
        value = evidence.adjusted_series(book, "SYN.A", dates, "2025-01-06T15:00:00+08:00")
        self.assertEqual(value, {"2025-01-06": D("10")})

    def test_future_sessions_are_never_returned(self):
        dates = {"2025-01-06": "10", "2025-01-07": "10"}
        book = evidence.EvidenceBook().add(dividend())
        value = evidence.adjusted_series(book, "SYN.A", dates, "2025-01-06T15:00:00+08:00")
        self.assertEqual(list(value), ["2025-01-06"])

    def test_split_keeps_the_old_anchor_and_restores_the_gap_after(self):
        dates = {"2025-01-09": "10", "2025-01-10": "5"}
        book = evidence.EvidenceBook().add(split())
        value = evidence.adjusted_series(book, "SYN.A", dates, "2025-01-10T15:00:00+08:00")
        self.assertEqual(value["2025-01-09"], D("10"))     # old base untouched
        self.assertEqual(value["2025-01-10"], D("10"))     # 5 x 2/1 rebuilt on the old base

    def test_dividend_without_an_evidence_factor_fails_closed(self):
        book = evidence.EvidenceBook().add(dividend(adjust_factor=None))
        with self.assertRaises(evidence.EvidenceError):
            evidence.adjusted_series(book, "SYN.A", {"2025-01-08": "9"},
                                     "2025-01-08T15:00:00+08:00")

    def test_late_correction_does_not_change_a_past_signal(self):
        dates = {"2025-01-06": "10"}
        early = "2025-01-06T15:00:00+08:00"
        book = evidence.EvidenceBook().add(dividend())
        frozen = evidence.adjusted_series(book, "SYN.A", dates, early)
        book.add(dividend(event_id="div-2", cash_per_share="2.00", version=2,
                          supersedes="div-1", adjust_factor="0.80",
                          announced_at="2025-01-20T09:00:00+08:00",
                          available_at="2025-01-20T09:30:00+08:00"))
        self.assertEqual(evidence.adjusted_series(book, "SYN.A", dates, early), frozen)


class OracleDividendTests(unittest.TestCase):
    def test_oracle_table(self):
        rows = run_synthetic.scenario_dividend()
        self.assertEqual([(r["phase"], r["qty"], r["market"], r["receivable"],
                           r["cash"], r["nav"]) for r in rows], [
            ("record", "100", "1000.00", "0.00", "0.00", "1000.00"),
            ("ex", "100", "900.00", "100.00", "0.00", "1000.00"),
            ("pre-pay", "100", "950.00", "100.00", "0.00", "1050.00"),
            ("paid", "100", "950.00", "0.00", "100.00", "1050.00"),
        ])

    def test_receivable_cannot_be_spent_and_buy_after_ex_has_no_entitlement(self):
        event = dividend()
        book = ledger.Ledger(cash=D("0.00"))
        book.positions = {"SYN.A": D(100)}
        book.freeze_entitlement(event)
        book.mark_ex_date(event)
        with self.assertRaises(evidence.EvidenceError):
            book.buy("SYN.B", D(1), D("50.00"))
        fresh = ledger.Ledger(cash=D("1000"))
        with self.assertRaises(evidence.EvidenceError):
            fresh.mark_ex_date(event)

    def test_sell_after_record_keeps_the_entitlement_and_actions_are_idempotent(self):
        event = dividend()
        book = ledger.Ledger(cash=D("0"))
        book.positions = {"SYN.A": D(100)}
        book.freeze_entitlement(event)
        book.sell("SYN.A", D(100), D("9.00"))
        book.mark_ex_date(event)
        book.mark_ex_date(event)
        book.pay(event)
        book.pay(event)
        self.assertEqual(book.receivable, D("0.00"))
        self.assertEqual(book.cash, D("1000.00"))


class OracleSplitTests(unittest.TestCase):
    def test_oracle_split_budget(self):
        payload = run_synthetic.scenario_split()
        self.assertEqual(payload["conversion"]["SYN.A"], ["100", "200"])
        self.assertEqual(payload["tight"]["trades"], [])
        self.assertEqual(payload["tight"]["rejected"][0]["reason"], "BUDGET_EXCEEDED")
        self.assertEqual(payload["tight"]["cash"], "150.00")
        self.assertEqual(payload["loose"]["cash"], "50.00")
        self.assertEqual(payload["loose"]["positions"], {"SYN.A": "200", "SYN.B": "100"})
        self.assertEqual(payload["loose"]["nav"], "1150.00")

    def test_fractional_split_without_rule_is_refused(self):
        book = ledger.Ledger(cash=D("0"))
        book.positions = {"SYN.A": D(101)}
        with self.assertRaises(evidence.EvidenceError):
            book.apply_split(split(ratio_num=3, ratio_den=2, rounding=None))

    def test_replaying_a_split_is_refused(self):
        book = ledger.Ledger(cash=D("0"))
        book.positions = {"SYN.A": D(100)}
        book.apply_split(split())
        with self.assertRaises(evidence.EvidenceError):
            book.apply_split(split())


class SplitInventoryTests(unittest.TestCase):
    def _book(self):
        return ledger.Ledger(positions={"SYN.A": D(100), "SYN.B": D(75)}, cash=D(7))

    def test_conversion_touches_only_the_target_security(self):
        book = self._book()
        book.apply_split(split(rounding="exact"))
        self.assertEqual(book.positions, {"SYN.A": D(200), "SYN.B": D(75)})
        self.assertEqual(book.cash, D(7))

    def test_announced_ceiling_merge_keeps_cash_and_flags_odd_lot(self):
        book = self._book()
        result = book.apply_split(split(ratio_num=30912005, ratio_den=100000000,
                                        rounding="ceil"))
        self.assertEqual(book.positions["SYN.A"], D(31))
        self.assertEqual(book.positions["SYN.B"], D(75))
        self.assertEqual(book.cash, D(7))
        self.assertTrue(result["odd_lot"]["SYN.A"])

    def test_exact_remainder_refusal_changes_nothing(self):
        book = self._book()
        before = dict(book.positions)
        with self.assertRaises(evidence.EvidenceError):
            book.apply_split(split(ratio_num=30912005, ratio_den=100000000, rounding="exact"))
        self.assertEqual(book.positions, before)
        self.assertEqual(book.cash, D(7))
        self.assertNotIn("split-1:split", book.applied)

    def test_pending_targets_are_cancelled_only_for_the_target(self):
        book = self._book()
        result = book.apply_split(split(rounding="exact"),
                                  pending_targets={"SYN.A": D(100), "SYN.B": D(75)})
        self.assertIn("SYN.A", result["cancelled_targets"])
        self.assertNotIn("SYN.B", result["cancelled_targets"])
        self.assertEqual(book.positions["SYN.B"], D(75))

    def test_missing_position_is_refused_without_side_effects(self):
        book = ledger.Ledger(positions={"SYN.B": D(75)}, cash=D(7))
        with self.assertRaises(evidence.EvidenceError):
            book.apply_split(split(rounding="exact"))
        self.assertEqual(book.positions, {"SYN.B": D(75)})
        self.assertEqual(book.cash, D(7))


class ExDateCashPostingTests(unittest.TestCase):
    def test_cash_is_posted_at_the_ex_date_close_when_only_the_ex_date_is_known(self):
        action = dividend(record_date=None, pay_date=None)
        book = ledger.Ledger(cash=D("0.00"))
        book.positions = {"SYN.A": D(100)}
        book.post_ex_date_cash(action)
        self.assertEqual(book.cash, D("100.00"))
        self.assertEqual(book.receivable, D("0.00"))

    def test_explicit_record_pay_path_still_works(self):
        action = dividend()
        book = ledger.Ledger(cash=D("0.00"))
        book.positions = {"SYN.A": D(100)}
        book.freeze_entitlement(action)
        book.post_ex_date_cash(action)
        self.assertEqual(book.cash, D("100.00"))
        self.assertEqual(book.receivable, D("0.00"))

    def test_posting_without_a_holding_is_refused(self):
        action = dividend(record_date=None, pay_date=None)
        book = ledger.Ledger(cash=D("0.00"))
        with self.assertRaises(evidence.EvidenceError):
            book.post_ex_date_cash(action)


class StatusTests(unittest.TestCase):
    def test_open_price_alone_is_unknown(self):
        status = contracts.trading_status("SYN.A", "2025-01-06",
                                          open_bar={"high": 1.01, "low": 1.01})
        self.assertEqual((status.state, status.can_buy, status.can_sell),
                         ("UNKNOWN", False, False))

    def test_halt_and_late_resume_block_both(self):
        halt = contracts.trading_status("A", "2025-01-10",
                                        halt_evidence={"source": "n", "as_of": "t",
                                                       "evidence_id": "h"})
        late = contracts.trading_status("A", "2025-01-10",
                                        late_resume_evidence={"source": "n", "as_of": "t",
                                                              "evidence_id": "l"})
        for status in (halt, late):
            self.assertFalse(status.can_buy or status.can_sell)

    def test_one_price_limits_block_only_one_direction(self):
        up = contracts.trading_status("A", "2025-01-10",
                                      open_quote={**QUOTE, "bid": "11.00", "ask": "11.00"},
                                      limit_rule=RULE)
        down = contracts.trading_status("A", "2025-01-10",
                                        open_quote={**QUOTE, "bid": "9.00", "ask": "9.00"},
                                        limit_rule=RULE)
        self.assertEqual((up.state, up.can_buy, up.can_sell), ("LIMIT_UP", False, True))
        self.assertEqual((down.state, down.can_buy, down.can_sell), ("LIMIT_DOWN", True, False))

    def test_open_with_quote_evidence_allows_both(self):
        status = contracts.trading_status("A", "2025-01-10", open_quote=QUOTE)
        self.assertEqual((status.state, status.can_buy, status.can_sell), ("OPEN", True, True))

    def test_close_only_pattern_is_only_a_research_assumption(self):
        claim = contracts.close_only_limit_claim({"high": 11.0, "low": 11.0}, 0.1, 10.0)
        self.assertTrue(claim.research_assumption)
        with self.assertRaises(contracts.ContractError):
            claim.validate()


class OracleStatusTests(unittest.TestCase):
    def test_directional_execution(self):
        payload = run_synthetic.scenario_status()
        self.assertEqual((payload["halt"]["can_buy"], payload["halt"]["can_sell"]), (False, False))
        self.assertEqual((payload["limit_up"]["can_buy"], payload["limit_up"]["can_sell"]),
                         (False, True))
        self.assertEqual((payload["limit_down"]["can_buy"], payload["limit_down"]["can_sell"]),
                         (True, False))
        self.assertEqual(payload["bar_only"]["state"], "UNKNOWN")


class PartitionTests(unittest.TestCase):
    def _store(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE)
        root = Path(tmp.name)
        (root / "is").mkdir()
        (root / "oos").mkdir()
        (root / "is" / "panel.json").write_text("{}", encoding="utf-8")
        (root / "oos" / "panel.json").write_text("{}", encoding="utf-8")
        return tmp, root, contracts.SealedStore(root)

    def test_dates_and_digests_are_bound(self):
        tmp, root, store = self._store()
        try:
            manifest = store.manifest()
            self.assertLess(manifest["is"]["last"], manifest["oos"]["first"])
            self.assertEqual(len(manifest["is"]["sha256"]), 64)
        finally:
            tmp.cleanup()

    def test_research_reads_is_and_oos_read_is_refused(self):
        tmp, root, store = self._store()
        try:
            self.assertEqual(store.read_is(), b"{}")
            with self.assertRaises(contracts.ContractError):
                store.read_oos()
            with self.assertRaises(contracts.ContractError):
                store.read_is("../oos/panel.json")
        finally:
            tmp.cleanup()

    def test_new_object_cannot_reissue_a_ticket(self):
        tmp, root, store = self._store()
        try:
            store.unlock_evaluation("synthetic-evaluator")
            store.evaluate_once()
            with self.assertRaises(contracts.ContractError):
                contracts.SealedStore(root).unlock_evaluation("synthetic-evaluator")
        finally:
            tmp.cleanup()

    def test_no_isolation_claim(self):
        tmp, root, store = self._store()
        try:
            with self.assertRaises(contracts.ContractError):
                store.claim_isolated()
        finally:
            tmp.cleanup()


class EndToEndCliTests(unittest.TestCase):
    def test_data_driven_cli_timeline(self):
        import run_cli
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            out = Path(tmp) / "out"
            payload = run_cli.run(HERE / "fixtures" / "end_to_end.json", out)
            ledger = json.loads((out / "ledger.json").read_text(encoding="utf-8"))
        days = {d["session"]: d for d in payload["days"]}
        self.assertEqual(days["2025-01-08"]["positions"], {"SYN.A": "100"})
        self.assertEqual(D(days["2025-01-08"]["cash"]), D("9099.73"))
        self.assertEqual(D(days["2025-01-09"]["receivable"]), D("100.00"))
        self.assertEqual(D(days["2025-01-10"]["cash"]), D("9199.73"))
        self.assertEqual(days["2025-01-10"]["positions"], {"SYN.A": "200"})
        for day in payload["days"]:
            self.assertEqual(D(day["cash"]) + D(day["market_value"]) + D(day["receivable"]),
                             D(day["nav"]))
        kinds = [a["kind"] for d in ledger["days"] for a in d["applied"]]
        self.assertIn("dividend_record", kinds)
        self.assertIn("dividend_ex", kinds)
        self.assertIn("dividend_pay", kinds)
        self.assertIn("split", kinds)


class PartitionContractTests(unittest.TestCase):
    def _fixture(self, folder):
        import hashlib
        root = folder / "store"
        (root / "is").mkdir(parents=True)
        (root / "oos").mkdir(parents=True)
        is_blob = b'{"sessions":["2025-01-06"]}'
        oos_blob = b'{"sessions":["2025-07-07"]}'
        (root / "is" / "panel.json").write_bytes(is_blob)
        (root / "oos" / "panel.json").write_bytes(oos_blob)
        manifest = {
            "ticket_id": "ticket-1",
            "is": {"first": "2025-01-01", "last": "2025-06-30",
                   "sha256": hashlib.sha256(is_blob).hexdigest()},
            "oos": {"first": "2025-07-01", "last": "2025-12-31",
                    "sha256": hashlib.sha256(oos_blob).hexdigest()},
        }
        path = folder / "trusted-manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return root, path

    def test_oos_is_closed_until_authorised(self):
        import partition
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            root, manifest = self._fixture(Path(tmp))
            store = partition.SealedPartition(root, manifest)
            self.assertEqual(store.read_is(), b'{"sessions":["2025-01-06"]}')
            with self.assertRaises(partition.PartitionError):
                store.read_oos()

    def test_ticket_is_bound_and_single_use(self):
        import partition
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            root, manifest = self._fixture(Path(tmp))
            store = partition.SealedPartition(root, manifest)
            with self.assertRaises(partition.PartitionError):
                store.authorise("wrong-ticket", "fp-1")
            store.authorise("ticket-1", "fp-1")
            result = store.evaluate_once("fp-1")
            self.assertFalse(result["physical_isolation"])
            with self.assertRaises(partition.PartitionError):
                store.evaluate_once("fp-1")
            with self.assertRaises(partition.PartitionError):
                partition.SealedPartition(root, manifest).authorise("ticket-1", "fp-1")

    def test_failed_evaluation_still_spends_the_ticket(self):
        import partition
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            root, manifest = self._fixture(Path(tmp))
            store = partition.SealedPartition(root, manifest)
            store.authorise("ticket-1", "fp-1")
            with self.assertRaises(partition.PartitionError):
                store.evaluate_once("different-fingerprint")
            with self.assertRaises(partition.PartitionError):
                store.authorise("ticket-1", "fp-1")

    def test_panel_change_after_issue_is_detected(self):
        import partition
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            root, manifest = self._fixture(Path(tmp))
            store = partition.SealedPartition(root, manifest)
            store.authorise("ticket-1", "fp-1")
            (root / "oos" / "panel.json").write_bytes(b'{"tampered":true}')
            with self.assertRaises(partition.PartitionError):
                store.evaluate_once("fp-1")


class PartitionHardeningTests(unittest.TestCase):
    def _store(self, folder, oos_sessions=("2025-07-07",)):
        import hashlib
        root = folder / "store"
        (root / "is").mkdir(parents=True)
        (root / "oos").mkdir(parents=True)
        is_blob = b'{"sessions":["2025-01-06"]}'
        oos_blob = json.dumps({"sessions": list(oos_sessions)}).encode()
        (root / "is" / "panel.json").write_bytes(is_blob)
        (root / "oos" / "panel.json").write_bytes(oos_blob)
        manifest = {"ticket_id": "ticket-1",
                    "is": {"first": "2025-01-01", "last": "2025-06-30",
                           "sha256": hashlib.sha256(is_blob).hexdigest()},
                    "oos": {"first": "2025-07-01", "last": "2025-12-31",
                            "sha256": hashlib.sha256(oos_blob).hexdigest()}}
        path = folder / "manifest.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return root, path

    def test_manifest_change_after_authorisation_is_rejected(self):
        import partition
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            root, manifest = self._store(Path(tmp))
            store = partition.SealedPartition(root, manifest)
            store.authorise("ticket-1", "fp")
            data = json.loads(manifest.read_text(encoding="utf-8"))
            data["oos"]["last"] = "2025-12-30"
            manifest.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(partition.PartitionError):
                store.evaluate_once("fp")

    def test_empty_oos_sessions_are_rejected(self):
        import partition
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            root, manifest = self._store(Path(tmp), oos_sessions=())
            store = partition.SealedPartition(root, manifest)
            store.authorise("ticket-1", "fp")
            with self.assertRaises(partition.PartitionError):
                store.evaluate_once("fp")

    def test_failed_attempt_cannot_be_retried(self):
        import partition
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            root, manifest = self._store(Path(tmp))
            store = partition.SealedPartition(root, manifest)
            store.authorise("ticket-1", "fp")
            with self.assertRaises(partition.PartitionError):
                store.evaluate_once("wrong-fingerprint")
            with self.assertRaises(partition.PartitionError):
                store.evaluate_once("fp")


class PublicCoverageTests(unittest.TestCase):
    def _matrix(self):
        import json
        path = HERE / "public_coverage" / "coverage_matrix.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_thirteen_non_broad_funds_with_unique_codes(self):
        matrix = self._matrix()
        codes = [fund["code"] for fund in matrix["funds"]]
        self.assertEqual(len(codes), 13)
        self.assertEqual(len(set(codes)), 13)
        self.assertNotIn("sh.510300", codes)      # broad-base funds belong to the controller

    def test_every_action_is_date_only_with_a_public_source(self):
        for fund in self._matrix()["funds"]:
            for action in fund.get("actions", []):
                self.assertEqual(action["time_precision"], "date-only")
                self.assertTrue(action["source_url"].startswith("http"))
                self.assertEqual(action["version"], 1)

    def test_unknowns_are_explicit_rather_than_guessed(self):
        for fund in self._matrix()["funds"]:
            for kind in ("cash_dividend", "split"):
                self.assertIsInstance(fund["coverage"].get(kind), str)
                self.assertTrue(fund["coverage"][kind].strip())
        unknown = [f["code"] for f in self._matrix()["funds"]
                   if f["coverage"]["cash_dividend"] == "unknown"]
        self.assertIn("sh.512480", unknown)
        self.assertIn("sh.512660", unknown)

    def test_annual_report_statements_are_year_scoped(self):
        for fund in self._matrix()["funds"]:
            for statement in fund.get("statements", []):
                self.assertEqual(statement["source_type"], "official_report")
                self.assertIn("scope_years", statement)


class SplitInventoryCliTests(unittest.TestCase):
    def _fixture(self, effective="2025-01-10"):
        dates = ["2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09", "2025-01-10"]
        closes = {"SYN.A": {"2025-01-06": "5", "2025-01-07": "5", "2025-01-08": "2.5",
                            "2025-01-09": "2.5", "2025-01-10": "1.25"},
                  "SYN.B": {"2025-01-06": "4", "2025-01-07": "4.4", "2025-01-08": "4.4",
                            "2025-01-09": "2.2", "2025-01-10": "2.2"}}
        opens = {"SYN.A": {"2025-01-06": "5", "2025-01-07": "5", "2025-01-08": "5",
                           "2025-01-09": "2.5", "2025-01-10": "1.25"},
                 "SYN.B": {"2025-01-06": "4", "2025-01-07": "4", "2025-01-08": "4.4",
                           "2025-01-09": "4.4", "2025-01-10": "2.2"}}
        split_action = {"event_id": "split-1", "symbol": "SYN.A", "kind": "split",
                        "announced_at": "2025-01-07T14:00:00+08:00",
                        "available_at": "2025-01-07T14:30:00+08:00",
                        "effective_at": effective, "record_date": None, "pay_date": None,
                        "ratio_num": 2, "ratio_den": 1, "rounding": "exact",
                        "source": "synthetic", "evidence_id": "ev-split"}
        status = {d: {s: {"quote": {"symbol": s, "bid": opens[s][d], "ask": opens[s][d],
                                   "source": "synthetic", "as_of": f"{d}T09:25:00+08:00",
                                   "evidence_id": "q"}} for s in opens} for d in dates}
        return {"calendar": dates, "symbols": list(closes), "initial_cash": "10000",
                "portfolio_budget": "2000", "per_symbol_budget": "1000", "fee_rate": "0",
                "decision": {"time_of_day": "15:10:00", "utc_offset": "+08:00"},
                "opens": opens, "closes": closes, "actions": [split_action], "status": status}

    def _run(self, fixture):
        import run_cli
        folder = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        path = root / "fixture.json"
        path.write_text(json.dumps(fixture), encoding="utf-8")
        return run_cli.run(path, root / "out")

    def test_split_without_position_cancels_only_that_target_and_keeps_the_other_order(self):
        payload = self._run(self._fixture(effective="2025-01-08"))
        day = payload["days"][2]        # split effective, A not held yet
        split_events = [a for a in day["applied"] if a["kind"] == "split"]
        self.assertEqual(len(split_events), 1)
        self.assertEqual(split_events[0]["held"], "0")
        self.assertIsNone(split_events[0]["converted"])
        self.assertIn("SYN.A", split_events[0]["cancelled"])
        self.assertEqual([t["symbol"] for t in day["orders"]["trades"]], ["SYN.B"])
        self.assertNotIn("SYN.A", day["positions"])

    def test_quiet_day_split_creates_no_orders(self):
        # split lands before any decision exists: there is no instruction, so the CLI
        # must not fabricate one (a fabricated target would sell an unmentioned holding)
        dates = ["2025-01-06", "2025-01-07", "2025-01-08"]
        flat = {"SYN.A": "5", "SYN.B": "4"}
        opens = {s: {d: flat[s] for d in dates} for s in flat}
        split_action = {"event_id": "split-1", "symbol": "SYN.A", "kind": "split",
                        "announced_at": "2025-01-06T08:00:00+08:00",
                        "available_at": "2025-01-06T08:30:00+08:00",
                        "effective_at": "2025-01-07", "record_date": None, "pay_date": None,
                        "ratio_num": 2, "ratio_den": 1, "rounding": "exact",
                        "source": "synthetic", "evidence_id": "ev-split"}
        status = {d: {s: {"quote": {"symbol": s, "bid": opens[s][d], "ask": opens[s][d],
                                   "source": "synthetic", "as_of": f"{d}T09:25:00+08:00",
                                   "evidence_id": "q"}} for s in opens} for d in dates}
        fixture = {"calendar": dates, "symbols": list(flat), "initial_cash": "10000",
                   "portfolio_budget": "2000", "per_symbol_budget": "1000", "fee_rate": "0",
                   "decision": {"time_of_day": "15:10:00", "utc_offset": "+08:00"},
                   "opens": opens, "closes": opens, "actions": [split_action], "status": status}
        payload = self._run(fixture)
        day = payload["days"][1]
        split_events = [a for a in day["applied"] if a["kind"] == "split"]
        self.assertEqual(len(split_events), 1)
        self.assertFalse(split_events[0]["continuation"])
        self.assertEqual(day["orders"]["trades"], [])
        self.assertEqual(day["positions"], {})

    def test_split_with_position_cancels_only_that_security_and_keeps_the_other_order(self):
        payload = self._run(self._fixture())
        day = payload["days"][4]        # split effective after A was bought
        split_events = [a for a in day["applied"] if a["kind"] == "split"]
        self.assertEqual(len(split_events), 1)
        converted = split_events[0]["converted"]
        self.assertIn("SYN.A", converted)
        self.assertEqual(int(converted["SYN.A"][1]), 2 * int(converted["SYN.A"][0]))
        self.assertIn("SYN.A", split_events[0]["cancelled"])
        traded = [t["symbol"] for t in day["orders"]["trades"]]
        self.assertIn("SYN.B", traded)   # unrelated pending order survives the split


class Phase1PassthroughTests(unittest.TestCase):
    """The real Phase 1 loader must accept the per-session signal_decision rule."""

    def _config(self, folder: Path, available_at: str):
        import sys
        sys.path.insert(0, str(PHASE1))
        import research_entry as p1
        sessions = ["2025-01-06", "2025-01-07"]
        data = folder / "data.json"
        data.write_text(json.dumps({"sessions": sessions, "rows": [
            {"symbol": "A", "session": s, "open_milli": 1000, "close_milli": 1000}
            for s in sessions]}), encoding="utf-8")
        signal = folder / "signal.json"
        signal.write_text(json.dumps({"rows": [
            {"symbol": "A", "session": s, "close_milli": 1000, "available_at": available_at}
            for s in sessions]}), encoding="utf-8")
        track = {"name": "t", "kind": "raw", "source": "synthetic",
                 "snapshot_version": "v1", "available_at": "close"}
        return p1, {
            "schema": p1.SCHEMA_VERSION, "symbols": ["A"], "mode": "per_symbol",
            "initial_cash": "1000", "position_budget": "100", "fee_rate": "0.0003",
            "default_direction_state": "assumed_open",
            "tracks": {"signal": {**track, "kind": "back_adjusted"},
                       "execution": dict(track)},
            "data": {"kind": "json", "path": str(data), "signal_path": str(signal)},
            "expected": {"data_sha256": p1.sha256_file(data),
                         "signal_sha256": p1.sha256_file(signal)},
            "signal_decision": evidence.phase1_signal_decision("2025-01-06", "15:00:00", "+08:00"),
            "events": [],
        }

    def test_accepted_when_points_are_available_before_the_local_close(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            p1, config = self._config(folder, "2025-01-06T14:30:00+08:00")
            dataset = p1.load_dataset(config)          # real Phase 1 validation path
            self.assertEqual(dataset.sessions, ["2025-01-06", "2025-01-07"])

    def test_rejected_when_a_point_arrives_after_its_session_decision(self):
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            folder = Path(tmp)
            p1, config = self._config(folder, "2025-01-07T16:00:00+08:00")
            with self.assertRaises(p1.ConfigError):
                p1.load_dataset(config)


if __name__ == "__main__":
    unittest.main(verbosity=2)
