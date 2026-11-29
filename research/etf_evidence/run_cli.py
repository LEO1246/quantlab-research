"""Data-driven synthetic end-to-end CLI.

One book, one decision pipeline:
  trusted synthetic panels -> real Phase 1 loader (signal_decision passthrough)
  -> PIT evidence -> adjusted signal at the close -> targets
  -> corporate actions merged per day -> next-open execution with directional status
  -> independent ledger (cash, receivable, positions, fees).

No real market data, no network, no permissions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
PHASE1 = HERE.parent / "phase1"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(PHASE1))

import core                      # noqa: E402
import research_entry as p1      # noqa: E402
from dataview import build_view  # noqa: E402

from contracts import trading_status          # noqa: E402
from evidence import CorporateAction, EvidenceBook, adjusted_series, phase1_signal_decision  # noqa: E402
from ledger import Ledger                     # noqa: E402

D = Decimal
SCHEMA = "etf-evidence/end-to-end/v1"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_phase1_config(fixture: dict, folder: Path) -> dict:
    calendar = fixture["calendar"]
    rows = [{"symbol": symbol, "session": session,
             "open_milli": int(round(D(str(fixture["opens"][symbol][session])) * 1000)),
             "close_milli": int(round(D(str(fixture["closes"][symbol][session])) * 1000))}
            for session in calendar for symbol in fixture["symbols"]]
    data = folder / "prices.json"
    data.write_text(json.dumps({"sessions": calendar, "rows": rows}), encoding="utf-8")
    signal = folder / "signal.json"
    decision = fixture["decision"]
    signal.write_text(json.dumps({"rows": [
        {"symbol": symbol, "session": session,
         "close_milli": int(round(D(str(fixture["closes"][symbol][session])) * 1000)),
         "available_at": f"{session}T{decision['time_of_day']}{decision['utc_offset']}"}
        for session in calendar for symbol in fixture["symbols"]]}), encoding="utf-8")
    track = {"name": "synthetic-raw", "kind": "raw", "source": "synthetic",
             "snapshot_version": "v1", "available_at": "close"}
    config = {
        "schema": p1.SCHEMA_VERSION, "symbols": fixture["symbols"], "mode": "per_symbol",
        "initial_cash": str(fixture["initial_cash"]), "position_budget": str(fixture["portfolio_budget"]),
        "fee_rate": str(fixture["fee_rate"]), "default_direction_state": "unknown",
        "tracks": {"signal": {**track, "kind": "back_adjusted"}, "execution": dict(track)},
        "data": {"kind": "json", "path": str(data), "signal_path": str(signal)},
        "expected": {"data_sha256": _sha(data), "signal_sha256": _sha(signal)},
        "signal_decision": phase1_signal_decision("synthetic", decision["time_of_day"],
                                                  decision["utc_offset"]),
        "events": [],
    }
    return config


def load_evidence(fixture: dict) -> EvidenceBook:
    book = EvidenceBook()
    for raw in fixture.get("actions", []):
        book.add(CorporateAction(**raw))
    return book


def status_for(fixture, symbol, session):
    raw = fixture.get("status", {}).get(session, {}).get(symbol, {})
    return trading_status(symbol, session, halt_evidence=raw.get("halt"),
                          late_resume_evidence=raw.get("late"),
                          open_quote=raw.get("quote"), limit_rule=raw.get("rule"))


def run(fixture_path: Path, out_dir: Path):
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    work = out_dir / "inputs"
    work.mkdir(parents=True, exist_ok=True)
    config = build_phase1_config(fixture, work)
    dataset = p1.load_dataset(config)          # real Phase 1 validation path
    evidence = load_evidence(fixture)
    ledger = Ledger(cash=D(str(fixture["initial_cash"])))
    per_budget = D(str(fixture["portfolio_budget"]))
    symbol_budget = D(str(fixture["per_symbol_budget"]))
    fee = D(str(fixture["fee_rate"]))
    days, pending = [], None
    for index, session in enumerate(dataset.sessions):
        decision_instant = (f"{session}T{fixture['decision']['time_of_day']}"
                            f"{fixture['decision']['utc_offset']}")
        # merge today's corporate actions in order: freeze, ex, pay, split
        applied = []
        for action in sorted(evidence.known_at(f"{session}T08:30:00+08:00"),
                             key=lambda a: (a.record_date or "", a.effective_at)):
            if action.effective_at == session:
                if action.kind == "cash_dividend":
                    ledger.mark_ex_date(action)
                    applied.append({"kind": "dividend_ex", "event": action.event_id,
                                    "receivable": str(ledger.receivable)})
                else:
                    # a split only rebases its own security; other pending orders stay
                    held = ledger.positions.get(action.symbol, D(0))
                    rebased = None
                    if held > 0:
                        result = ledger.apply_split(action, pending)
                        rebased = {k: [str(v[0]), str(v[1])]
                                   for k, v in result["converted"].items()}
                        odd = result["odd_lot"]
                    else:
                        result = {"cancelled_targets": {}, "odd_lot": {}}
                        odd = {}
                    cancelled = dict(result["cancelled_targets"])
                    if pending is None:
                        # no instruction at all: a split must not fabricate orders
                        continuation = False
                    elif action.symbol in pending:
                        cancelled.setdefault(action.symbol,
                                             {"old_target": pending[action.symbol],
                                              "reason": "SPLIT_REBASED"})
                        pending = {k: v for k, v in pending.items() if k != action.symbol}
                        if held > 0:
                            pending[action.symbol] = ledger.positions[action.symbol]
                            continuation = True
                        else:
                            continuation = False
                        if not pending:
                            pending = None
                    else:
                        # an existing target combination already says 0 for this
                        # security: that is an explicit clear-out, not a quiet day
                        continuation = False
                    applied.append({"kind": "split", "event": action.event_id,
                                    "held": str(held), "converted": rebased,
                                    "odd_lot": odd, "cancelled": cancelled,
                                    "continuation": continuation,
                                    "note": "signal rebased by evidence regardless of holding"})
            if action.pay_date == session:
                ledger.pay(action)
                applied.append({"kind": "dividend_pay", "event": action.event_id,
                                "cash": str(ledger.cash)})
        orders = ledger.execute(pending or {}, {s: status_for(fixture, s, session)
                                                for s in dataset.symbols},
                                {s: D(str(fixture["opens"][s][session])) for s in dataset.symbols},
                                per_budget, fee) if pending else {"trades": [], "rejected": []}
        # record-date freeze happens at the close, after the opening trade
        for action in evidence.known_at(decision_instant):
            if action.kind == "cash_dividend" and action.record_date == session:
                ledger.freeze_entitlement(action)
                applied.append({"kind": "dividend_record", "event": action.event_id,
                                "locked": str(ledger.locked[action.event_id]["amount"])})
        prices = {s: D(str(fixture["closes"][s][session])) for s in dataset.symbols}
        days.append({"session": session, "applied": applied,
                     "orders": {"trades": [{k: str(v) if hasattr(v, "quantize") else v
                                            for k, v in trade.items()}
                                           for trade in orders["trades"]],
                                "rejected": orders["rejected"]},
                     "positions": {k: str(v) for k, v in ledger.positions.items()},
                     "cash": str(ledger.cash), "receivable": str(ledger.receivable),
                     "market_value": str(ledger.market_value(prices)),
                     "nav": str(ledger.nav(prices))})
        # close decision from the truncated, evidence-based signal view
        view = build_view(dataset, index)
        if index + 1 >= len(dataset.sessions):
            break
        scores = []
        for symbol in dataset.symbols:
            history = {s: str(fixture["closes"][symbol][s]) for s in dataset.sessions}
            if view.is_full_day_blocked(symbol, session):
                continue                     # the audited view already knows today's halt
            series = adjusted_series(evidence, symbol, history, decision_instant)
            previous = dataset.sessions[index - 1] if index else None
            if previous is None or series.get(session) is None:
                continue
            prior_instant = (f"{previous}T{fixture['decision']['time_of_day']}"
                             f"{fixture['decision']['utc_offset']}")
            prior = adjusted_series(evidence, symbol,
                                    {previous: str(fixture["closes"][symbol][previous])},
                                    prior_instant)
            base = prior.get(previous)
            if not base:
                continue
            scores.append((series[session] / base, symbol))
        scores.sort(key=lambda item: (-item[0], item[1]))
        top = [symbol for _, symbol in scores[:2]]
        pending = {}
        for symbol in top:
            price_milli = int(round(D(str(fixture["closes"][symbol][session])) * 1000))
            shares = core.shares_for(price_milli, symbol_budget)
            if shares:
                pending[symbol] = D(shares)
        pending = pending or None
    payload = {"schema": SCHEMA, "fixture": fixture_path.name, "days": days,
               "config_sha256": _sha(work / "prices.json"),
               "note": "synthetic end-to-end prototype; not a historical result"}
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ledger.json").write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    return payload


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, default=HERE / "fixtures" / "end_to_end.json")
    parser.add_argument("--out", type=Path, default=HERE / "out")
    args = parser.parse_args(argv)
    payload = run(args.fixture, args.out)
    print(json.dumps({"days": len(payload["days"]), "status": "ok"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
