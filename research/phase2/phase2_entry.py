"""Phase 2 · synthetic multi-ETF weekly top-2 research entry.

Reuses the audited Phase 1 engine, dataset and read-only view unchanged:
``core.execute`` owns the book, fees and budget; ``dataview.build_view`` is the only
data surface the weekly strategy may read. This module adds the weekly schedule, the
two-symbol target construction and the reporting layer - nothing in Phase 1 changes.

Only synthetic inputs: no network, no real quotes, no custody data.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

HERE = Path(__file__).resolve().parent
PHASE1 = HERE.parent / "phase1"
sys.path.insert(0, str(PHASE1))

import core                      # noqa: E402  (Phase 1 engine, unchanged)
import research_entry as p1      # noqa: E402  (Phase 1 loader/receipts, unchanged)
from dataview import build_view  # noqa: E402

SCHEMA = "phase2-multi-etf/config/v1"
MODES = ("per_symbol", "atomic_skip")
HEX64 = re.compile(r"[0-9a-fA-F]{64}")


class ConfigError(core.P0):
    pass


def _structural(fn):
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ConfigError:
            raise
        except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation) as exc:
            raise ConfigError(f"malformed configuration: {type(exc).__name__}: {exc}")
    return wrapper


def sha256_file(path: Path):
    try:
        if not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def load_json(path: Path):
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"input unreadable: {path}: {exc}")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"input is not UTF-8: {path}: {exc}")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"malformed json {path}: {exc}")


def week_key(session: str):
    day = datetime.strptime(session, "%Y-%m-%d").date()
    year, week, _ = day.isocalendar()
    return (year, week)


def calendar_decision_days(calendar):
    """Last trading day of every ISO week in the EXPLICIT calendar.

    A real short week ends at its last declared trading day; a truncated backtest
    window simply does not contain that day, so it never closes a week early.
    """
    last = {}
    for session in calendar:
        last[week_key(session)] = session
    return set(last.values())


@_structural
def load_config(path: Path) -> dict:
    config = load_json(path)
    if not isinstance(config, dict):
        raise ConfigError("config must be a JSON object")
    if config.get("schema") != SCHEMA:
        raise ConfigError(f"schema mismatch: {config.get('schema')!r}")
    symbols = config.get("symbols")
    if not isinstance(symbols, list) or len(symbols) < 2 or len(set(symbols)) != len(symbols):
        raise ConfigError("symbols must be a unique list of at least two codes")
    calendar = config.get("calendar")
    if not isinstance(calendar, list) or not calendar:
        raise ConfigError("calendar must be an explicit list of trading dates")
    if calendar != sorted(calendar) or len(set(calendar)) != len(calendar):
        raise ConfigError("calendar must be sorted and unique")
    for value, label, positive in ((config.get("initial_cash"), "initial_cash", True),
                                   (config.get("portfolio_budget"), "portfolio_budget", True),
                                   (config.get("per_symbol_budget"), "per_symbol_budget", True),
                                   (config.get("fee_rate"), "fee_rate", False)):
        try:
            number = Decimal(str(value))
        except Exception:
            raise ConfigError(f"{label} is not a number")
        if not number.is_finite() or number < 0 or (positive and number <= 0):
            raise ConfigError(f"{label} is out of range")
    if Decimal(str(config["fee_rate"])) >= 1:
        raise ConfigError("fee_rate must be below 1")
    if config.get("mode") not in MODES:
        raise ConfigError("mode must be per_symbol or atomic_skip")
    if config.get("default_direction_state") not in ("assumed_open", "unknown"):
        raise ConfigError("default_direction_state is invalid")
    window = config.get("window")
    if not isinstance(window, dict) or not {"first", "last"} <= set(window):
        raise ConfigError("window must declare first and last")
    if window["first"] not in calendar or window["last"] not in calendar:
        raise ConfigError("window bounds must belong to the calendar")
    if calendar.index(window["first"]) > calendar.index(window["last"]):
        raise ConfigError("window is inverted")
    return config


def window_sessions(config):
    calendar, window = config["calendar"], config["window"]
    lo, hi = calendar.index(window["first"]), calendar.index(window["last"])
    return calendar[lo:hi + 1]


@_structural
def build_dataset(config: dict):
    sessions = window_sessions(config)
    data = Path(config["data"]["path"])
    payload = load_json(data)
    declared = payload.get("sessions") if isinstance(payload, dict) else None
    if declared != sessions:
        raise ConfigError("data sessions must match the declared window exactly")
    p1_config = {
        "schema": p1.SCHEMA_VERSION,
        "symbols": config["symbols"],
        "mode": config["mode"],
        "initial_cash": str(config["initial_cash"]),
        "position_budget": str(config["portfolio_budget"]),
        "fee_rate": str(config["fee_rate"]),
        "default_direction_state": config["default_direction_state"],
        "tracks": config["tracks"],
        "data": config["data"],
        "expected": config.get("expected", {}),
        "events": config.get("events", []),
    }
    return p1.load_dataset(p1_config)


def rank_candidates(view, symbols):
    """Adjacent-session return ratio via the Phase 1 comparison, ties by code."""
    if len(view.sessions) < 2:
        return []
    previous, current = view.sessions[-2], view.sessions[-1]
    left, right = {}, {}
    for symbol in sorted(symbols):
        if view.is_full_day_blocked(symbol, previous) or view.is_full_day_blocked(symbol, current):
            continue
        start = view.signal_price(previous, symbol)
        end = view.signal_price(current, symbol)
        if start and end:
            left[symbol] = start
            right[symbol] = end
    return core.rank(left, right)


def weekly_target(view, symbols, per_symbol_budget: Decimal, lot: int = 100):
    """Top two candidates; each sized with the Phase 1 exact lot maths.

    An unaffordable symbol keeps its own budget and is dropped on its own - the other
    candidate is never cancelled and the budget is never redistributed.
    """
    ranked = rank_candidates(view, symbols)
    if len(ranked) < 2:
        return None, ranked, {}
    target, notes = {}, {}
    for symbol in ranked[:2]:
        price = view.raw_close(view.sessions[-1], symbol)
        if price is None:
            notes[symbol] = "NO_SIZING_PRICE"
            continue
        shares = core.shares_for(price, per_symbol_budget, lot)
        if shares <= 0:
            notes[symbol] = "ZERO_SHARES"
            continue
        target[symbol] = shares
    return (target or None), ranked, notes


def position_gap(book, target):
    actual = {s: q for s, q in book.snapshot().items() if q > 0}
    want = {s: q for s, q in (target or {}).items() if q > 0}
    return actual, want, actual != want


def value_book(book, dataset, session):
    """Valuation goes through the Phase 1 helper so stale_ok rules are respected."""
    return core.value_positions(book, dataset, session)


def run_rotation(config, dataset, symbols, fee_rate):
    sessions = dataset.sessions
    calendar_days = calendar_decision_days(config["calendar"])
    decisions = {s for s in sessions if s in calendar_days}
    per_budget = Decimal(str(config["per_symbol_budget"]))
    total_budget = Decimal(str(config["portfolio_budget"]))
    book = core.Book(Decimal(str(config["initial_cash"])))
    days, weekly, pending = [], None, None
    reasons, omissions = {}, {}
    for index, session in enumerate(sessions):
        before = {s: q for s, q in book.snapshot().items() if q > 0}
        record = core.execute(book, pending, session, dataset, config["mode"], fee_rate, total_budget)
        after = {s: q for s, q in book.snapshot().items() if q > 0}
        market_value, stale = value_book(book, dataset, session)
        actual, want, gap = position_gap(book, weekly)
        days.append({
            "session": session,
            "execution": record,
            "cash": book.cash,
            "positions": book.snapshot(),
            "market_value": market_value,
            "stale_positions": stale,
            "locked_exposure": core.locked_exposure(book, dataset, session, record.get("locked", [])),
            "nav": book.cash + market_value,
            "target": dict(weekly) if weekly else {},
            "target_gap": gap,
        })
        # Classify refusals from the real pre-trade position and the target that was
        # actually sent - never from a presentation-level lock flag.
        if record["status"] == "SKIPPED":
            # a group refusal keeps its own reason; never invent per-leg reasons
            reasons.setdefault(session, []).append(f"SKIPPED:{record.get('reason') or 'UNKNOWN'}")
        elif pending is not None:
            locked_reason = {item["symbol"]: item["reason"] for item in record.get("locked", [])}
            rejected_reason = {item["symbol"]: item["reason"]
                               for item in record.get("rejected_buys", [])}
            for symbol in sorted(set(before) | set(pending)):
                want, held = pending.get(symbol, 0), before.get(symbol, 0)
                if want < held and after.get(symbol, 0) >= held:
                    reason = locked_reason.get(symbol) or dataset.can_sell(symbol, session)[1]
                    reasons.setdefault(session, []).append(f"SELL_BLOCKED:{symbol}:{reason}")
                elif want > held and after.get(symbol, 0) <= held:
                    reason = (rejected_reason.get(symbol) or locked_reason.get(symbol)
                              or dataset.can_buy(symbol, session)[1])
                    reasons.setdefault(session, []).append(f"BUY_NOT_FILLED:{symbol}:{reason}")
        if session in decisions:
            view = build_view(dataset, index)
            weekly, ranked, notes = weekly_target(view, symbols, per_budget)
            if weekly is None:
                label = (f"INSUFFICIENT_CANDIDATES:{len(ranked)}" if len(ranked) < 2
                         else "NO_AFFORDABLE_TARGET")
                reasons.setdefault(session, []).append(label)
                omissions[session] = label
            elif notes:
                reasons.setdefault(session, []).append(
                    "PARTIAL_TARGET:" + ",".join(f"{s}={r}" for s, r in sorted(notes.items())))
        pending = None
        if weekly:
            actual, want, gap = position_gap(book, weekly)
            if gap:
                pending = dict(weekly)
                # a held position that is still blocked is why the retry exists
                if session not in decisions and record["status"] != "SKIPPED":
                    reasons.setdefault(session, []).append("RETRY_UNMET_TARGET")
    return {"days": days, "reasons": reasons, "omissions": omissions,
            "decisions": sorted(decisions)}


def first_plan(config, dataset):
    """First decision that actually produced a target, for the fixed benchmark."""
    sessions = dataset.sessions
    calendar_days = calendar_decision_days(config["calendar"])
    per_budget = Decimal(str(config["per_symbol_budget"]))
    for index, session in enumerate(sessions):
        if session not in calendar_days:
            continue
        view = build_view(dataset, index)
        target, ranked, _notes = weekly_target(view, config["symbols"], per_budget)
        if target:
            next_index = index + 1
            if next_index >= len(sessions):
                return None, None, "NO_NEXT_OPEN"
            return session, sessions[next_index], None
    return None, None, "NO_VALID_PLAN"


def run_fixed_hold(config, dataset, fee_rate):
    """Fixed synthetic pool: the two lowest codes, entered at the first real plan's open."""
    pool = sorted(config["symbols"])[:2]
    decision, entry, failure = first_plan(config, dataset)
    if failure:
        return None, failure
    per_budget = Decimal(str(config["per_symbol_budget"]))
    target = {}
    for symbol in pool:
        price = dataset.execution.get(decision, {}).get(symbol)
        if price is None:
            return None, f"NO_SIZING_CLOSE:{symbol}"
        shares = core.shares_for(price, per_budget)
        if shares <= 0:
            return None, f"ZERO_SHARES:{symbol}"
        target[symbol] = shares
    book = core.Book(Decimal(str(config["initial_cash"])))
    days, entered = [], False
    for session in dataset.sessions:
        pending = None
        if not entered and session == entry:
            pending = dict(target)
        record = core.execute(book, pending, session, dataset, config["mode"], fee_rate,
                              Decimal(str(config["portfolio_budget"])))
        if session == entry:
            actual, want, gap = position_gap(book, target)
            if gap:
                return None, f"ENTRY_BLOCKED:{record.get('reason') or 'PARTIAL_FILL'}"
            entered = True
        market_value, stale = value_book(book, dataset, session)
        days.append({"session": session, "execution": record, "cash": book.cash,
                     "positions": book.snapshot(), "market_value": market_value,
                     "stale_positions": stale,
                     "locked_exposure": core.locked_exposure(book, dataset, session,
                                                             record.get("locked", [])),
                     "nav": book.cash + market_value, "target": dict(target) if entered else {},
                     "target_gap": False})
    return days, None


def metrics(days):
    if not days:
        return {}
    peak, worst = days[0]["nav"], Decimal("0.00")
    trades = [t for d in days for t in d["execution"]["trades"]]
    for day in days:
        peak = max(peak, day["nav"])
        if peak:
            worst = max(worst, (peak - day["nav"]) / peak)
    return {
        "end_nav": days[-1]["nav"],
        "max_drawdown_pct": (worst * 100).quantize(Decimal("0.0001")),
        "trade_count": len(trades),
        "fees_total": sum((t["fee"] for t in trades), Decimal("0.00")),
        "turnover": sum((t["turnover"] for t in trades), Decimal("0.00")),
        "rejected": sum(len(d["execution"].get("rejected_buys", [])) for d in days),
    }


def gap_report(days):
    rows = []
    for day in days:
        if not day.get("target"):
            continue
        actual = {s: q for s, q in (day.get("positions") or {}).items() if q > 0}
        want = {s: q for s, q in day["target"].items() if q > 0}
        if actual != want:
            rows.append({"session": day["session"], "actual": actual, "target": want,
                         "status": day["execution"]["status"],
                         "reason": day["execution"].get("reason")})
    return rows


def canonical(payload) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, default=str) + "\n").encode("utf-8")


def write_report(path, config, results, rotation, reasons, omissions):
    days = rotation["days"]
    lines = ["# Phase 2 · 合成多 ETF 周频前二（研究报告）", "",
             f"- 标的池：{', '.join(config['symbols'])}",
             f"- 区间：{days[0]['session']} 至 {days[-1]['session']}（{len(days)} 个交易日）",
             f"- 决策日：{', '.join(rotation['decisions']) or '无'}",
             f"- 初始现金 {config['initial_cash']}；组合预算 {config['portfolio_budget']}；"
             f"单标的 {config['per_symbol_budget']}；费率 {config['fee_rate']}",
             "", "## 方案结果", "", "| 方案 | 期末净值 | 最大回撤 | 成交 | 费用 | 拒单 |",
             "| --- | --- | --- | --- | --- | --- |"]
    for name, payload in results.items():
        if name == "omitted_benchmarks":
            continue
        m = payload["summary"]
        lines.append(f"| {name} | {m['end_nav']} | {m['max_drawdown_pct']}% | {m['trade_count']} | "
                     f"{m['fees_total']} | {m['rejected']} |")
    lines += ["", "## 基准遗漏", ""]
    if results.get("omitted_benchmarks"):
        for name, reason in results["omitted_benchmarks"].items():
            lines.append(f"- {name}：{reason}")
    else:
        lines.append("- 无，固定持有按首个有效计划的下一开盘建仓。")
    lines += ["", "## 持仓与目标差", ""]
    gaps = gap_report(days)
    if gaps:
        for row in gaps:
            lines.append(f"- {row['session']}：实际 {row['actual']} vs 目标 {row['target']}"
                         f"（{row['status']} {row['reason'] or ''}）")
    else:
        lines.append("- 无未解释差异。")
    lines += ["", "## 未成交与拒单", ""]
    if reasons:
        for session, items in sorted(reasons.items()):
            lines.append(f"- {session}：" + "；".join(items))
    else:
        lines.append("- 无。")
    lines += ["", "## 假设与边界", "",
              "- 全程合成输入；不联网、不读取真实行情。",
              "- 决策日取自显式交易日历中每个自然周最后一个交易日；样本截断不提前收周。",
              "- 固定 5,000 定量与 100 份整手不因预算不足而缩量；被拒目标等后续合法决策重评。",
              "- 结果只证明工程正确，不说明策略优劣。", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def preflight(config, receipt):
    expected = config.get("expected")
    if not isinstance(expected, dict):
        raise ConfigError("config.expected must be an object")
    data = config.get("data")
    if not isinstance(data, dict):
        raise ConfigError("config.data must be an object")
    for field, key, label in (("path", "data_sha256", "data"),
                              ("signal_path", "signal_sha256", "signal")):
        if field not in data:
            continue
        declared = data[field]
        if isinstance(declared, bool) or not isinstance(declared, str) or not declared.strip():
            raise ConfigError(f"data.{field} must be a non-empty path string")
        want = expected.get(key)
        if not isinstance(want, str) or not HEX64.fullmatch(want):
            raise ConfigError(f"expected.{key} must be a 64-character hex digest")
        digest = sha256_file(Path(declared))
        if digest is None:
            raise ConfigError(f"{label} unreadable: {declared}")
        if digest != want.lower():
            raise ConfigError(f"{label} digest mismatch")
        receipt["inputs"][label] = {"path": declared, "sha256": digest}
        receipt["checks"].append(f"{label}_digest")
    if not receipt["inputs"]:
        raise ConfigError("config.data declares no verified input")


def run(config_path: Path, out_dir: Path) -> dict:
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ConfigError(f"refusing to overwrite non-empty output: {out_dir}")
    receipt = {"schema": f"{SCHEMA}/receipt", "config_path": str(config_path),
               "config_sha256": None,
               "code": {"entry": sha256_file(HERE / "phase2_entry.py"),
                        "core": sha256_file(PHASE1 / "core.py"),
                        "dataview": sha256_file(PHASE1 / "dataview.py"),
                        "phase1_entry": sha256_file(PHASE1 / "research_entry.py")},
               "inputs": {}, "checks": [], "status": "running"}
    try:
        receipt["config_sha256"] = sha256_file(config_path)
        if receipt["config_sha256"] is None:
            raise ConfigError(f"config unreadable: {config_path}")
        config = load_config(config_path)
        preflight(config, receipt)
        dataset = build_dataset(config)
        receipt["checks"].append("dataset_loaded")
        rotation = run_rotation(config, dataset, config["symbols"], Decimal(str(config["fee_rate"])))
        zero = run_rotation(config, dataset, config["symbols"], Decimal("0"))
        fixed, omission = run_fixed_hold(config, dataset, Decimal(str(config["fee_rate"])))
        cash_days = [{"session": s, "cash": Decimal(str(config["initial_cash"])),
                      "market_value": Decimal("0.00"), "positions": {},
                      "nav": Decimal(str(config["initial_cash"])),
                      "execution": {"status": "NO_TARGET", "trades": [], "locked": []},
                      "target": {}, "target_gap": False}
                     for s in dataset.sessions]
        results = {
            "rotation": {"summary": metrics(rotation["days"]), "days": rotation["days"]},
            "rotation_zero_fee": {"summary": metrics(zero["days"]), "days": zero["days"]},
            "cash": {"summary": metrics(cash_days), "days": cash_days},
        }
        if fixed is None:
            results["omitted_benchmarks"] = {"fixed_hold": omission}
        else:
            results["fixed_hold"] = {"summary": metrics(fixed), "days": fixed}
        payload = {"schema": f"{SCHEMA}/ledger", "config": config,
                   "sessions": dataset.sessions, "decisions": rotation["decisions"],
                   "plans": results, "reasons": rotation["reasons"],
                   "omissions": rotation["omissions"], "gaps": gap_report(rotation["days"])}
        blob = canonical(payload)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "ledger.json").write_bytes(blob)
        write_report(out_dir / "report.md", config, results, rotation,
                     rotation["reasons"], rotation["omissions"])
        receipt.update({"status": "ok", "ledger_sha256": hashlib.sha256(blob).hexdigest(),
                        "finished_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        (out_dir / "receipt.json").write_bytes(canonical(receipt))
        return {"receipt": receipt, "ledger": payload}
    except core.P0 as exc:
        receipt.update({"status": "rejected",
                        "error": {"type": type(exc).__name__, "message": str(exc)},
                        "finished_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            if not any(out_dir.iterdir()) or (out_dir / "receipt.json").exists():
                (out_dir / "receipt.json").write_bytes(canonical(receipt))
        except OSError as write_exc:
            raise core.P0(f"output not writable: {write_exc}")
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        run(args.config, args.out)
    except core.P0 as exc:
        print(f"P0: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"status": "ok"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
