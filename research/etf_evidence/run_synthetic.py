"""Data-driven synthetic scenarios: dividend ledger, split budget, directional status.

Runs the ORACLE hand-calculations end to end (no real data, no network):
A cash dividend / receivable / pay, B split rebase with opening budget, C directional
status, D partition dates + digests + single-use authorisation.
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from contracts import ContractError, SealedStore, trading_status   # noqa: E402
from evidence import CorporateAction, EvidenceBook, adjusted_series  # noqa: E402
from ledger import Ledger                                            # noqa: E402

D = Decimal


def dividend_event():
    return CorporateAction(
        event_id="div-1", symbol="SYN.A", kind="cash_dividend",
        announced_at="2025-01-02T09:00:00+08:00",
        available_at="2025-01-02T09:30:00+08:00",
        effective_at="2025-01-08", record_date="2025-01-07", pay_date="2025-01-10",
        cash_per_share="1.00", currency="CNY", rounding="exact",
        adjust_factor="0.90", source="synthetic:notice", evidence_id="ev-div-1")


def split_event():
    return CorporateAction(
        event_id="split-1", symbol="SYN.A", kind="split",
        announced_at="2025-01-09T09:00:00+08:00",
        available_at="2025-01-09T09:30:00+08:00",
        effective_at="2025-01-10", record_date=None, pay_date=None,
        ratio_num=2, ratio_den=1, rounding="floor",
        source="synthetic:notice", evidence_id="ev-split-1")


def scenario_dividend():
    event = dividend_event()
    book = Ledger(cash=D("0.00"))
    book.positions = {"SYN.A": D(100)}          # position acquired earlier
    rows = []
    book.freeze_entitlement(event)
    rows.append(("record", book.positions["SYN.A"], book.market_value({"SYN.A": "10.00"}),
                 book.receivable, book.cash))
    book.mark_ex_date(event)
    rows.append(("ex", book.positions["SYN.A"], book.market_value({"SYN.A": "9.00"}),
                 book.receivable, book.cash))
    rows.append(("pre-pay", book.positions["SYN.A"], book.market_value({"SYN.A": "9.50"}),
                 book.receivable, book.cash))
    book.pay(event)
    rows.append(("paid", book.positions["SYN.A"], book.market_value({"SYN.A": "9.50"}),
                 book.receivable, book.cash))
    return [{"phase": p, "qty": str(q), "market": str(m), "receivable": str(r),
             "cash": str(c), "nav": str(m + r + c)} for p, q, m, r, c in rows]


def scenario_split():
    event = split_event()
    book = Ledger(cash=D("150.00"))
    book.positions = {"SYN.A": D(100)}          # pre-split position
    result = book.apply_split(event, pending_targets={"SYN.A": D(100)})
    prices = {"SYN.A": "5.00", "SYN.B": "1.00"}
    targets = {"SYN.A": D(200), "SYN.B": D(100)}
    statuses = {"SYN.A": trading_status("SYN.A", "2025-01-10",
                                        open_quote={"bid": "5.00", "ask": "5.00",
                                                    "source": "synthetic", "as_of": "2025-01-10T09:30:00+08:00",
                                                    "evidence_id": "q-1"}),
                "SYN.B": trading_status("SYN.B", "2025-01-10",
                                        open_quote={"bid": "1.00", "ask": "1.00",
                                                    "source": "synthetic", "as_of": "2025-01-10T09:30:00+08:00",
                                                    "evidence_id": "q-2"})}
    tight = Ledger(cash=D("150.00"))
    tight.positions = {"SYN.A": D(200)}
    tight_result = tight.execute(targets, statuses, prices, portfolio_budget=D("1099"))
    loose = Ledger(cash=D("150.00"))
    loose.positions = {"SYN.A": D(200)}
    loose_result = loose.execute(targets, statuses, prices, portfolio_budget=D("1100"))
    return {"conversion": {k: [str(v[0]), str(v[1])] for k, v in result["converted"].items()},
            "cancelled": result["cancelled_targets"],
            "tight": {"trades": tight_result["trades"], "rejected": tight_result["rejected"],
                      "cash": str(tight.cash), "positions": {k: str(v) for k, v in tight.positions.items()}},
            "loose": {"trades": loose_result["trades"], "rejected": loose_result["rejected"],
                      "cash": str(loose.cash), "positions": {k: str(v) for k, v in loose.positions.items()},
                      "nav": str(loose.nav({"SYN.A": "5.00", "SYN.B": "1.00"}))}}


def scenario_status():
    quote_ok = {"bid": "10.00", "ask": "10.00", "source": "synthetic",
                "as_of": "2025-01-10T09:30:00+08:00", "evidence_id": "q-open"}
    rule = {"upper": "11.00", "lower": "9.00", "rule_id": "mainboard-10pct", "rule_version": "v1",
            "source": "exchange", "as_of": "2025-01-10T09:15:00+08:00",
            "evidence_id": "limit-1"}
    return {
        "halt": trading_status("A", "2025-01-10",
                               halt_evidence={"source": "notice", "as_of": "2025-01-10T08:00:00+08:00",
                                              "evidence_id": "halt-1"}).__dict__,
        "late_resume": trading_status("A", "2025-01-10",
                                      late_resume_evidence={"source": "notice",
                                                            "as_of": "2025-01-10T09:40:00+08:00",
                                                            "evidence_id": "late-1"}).__dict__,
        "limit_up": trading_status("A", "2025-01-10",
                                   open_quote={"bid": "11.00", "ask": "11.00", "source": "synthetic",
                                               "as_of": "2025-01-10T09:30:00+08:00",
                                               "evidence_id": "q-up"},
                                   limit_rule=rule).__dict__,
        "limit_down": trading_status("A", "2025-01-10",
                                     open_quote={"bid": "9.00", "ask": "9.00", "source": "synthetic",
                                                 "as_of": "2025-01-10T09:30:00+08:00",
                                                 "evidence_id": "q-down"},
                                     limit_rule=rule).__dict__,
        "open": trading_status("A", "2025-01-10", open_quote=quote_ok).__dict__,
        "bar_only": trading_status("A", "2025-01-10", open_quote=None).__dict__,
    }


def scenario_partition(root: Path):
    (root / "is").mkdir(parents=True, exist_ok=True)
    (root / "oos").mkdir(parents=True, exist_ok=True)
    (root / "is" / "panel.json").write_text("{}", encoding="utf-8")
    (root / "oos" / "panel.json").write_text("{}", encoding="utf-8")
    store = SealedStore(root)
    manifest = store.manifest()
    ticket = store.unlock_evaluation("synthetic-evaluator")
    result = store.evaluate_once()
    second = None
    try:
        SealedStore(root).unlock_evaluation("synthetic-evaluator")
    except ContractError as exc:
        second = str(exc)
    return {"manifest": manifest, "ticket": {"ticket": ticket["ticket"]},
            "evaluate": result, "second_unlock": second}


def run(out_dir: Path):
    import tempfile
    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        payload = {"schema": "etf-evidence/synthetic/v1",
                   "dividend": scenario_dividend(),
                   "split": scenario_split(),
                   "status": scenario_status(),
                   "partition": scenario_partition(Path(tmp)),
                   "note": "synthetic only; not a historical result"}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ledger.json").write_text(json.dumps(payload, indent=2, default=str),
                                         encoding="utf-8")
    return payload


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=HERE / "out")
    args = parser.parse_args(argv)
    payload = run(args.out)
    print(json.dumps({"scenarios": list(payload.keys()), "status": "ok"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
