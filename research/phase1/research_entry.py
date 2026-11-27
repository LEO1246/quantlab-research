"""Config-driven local research entry (stage 1).

    python -B research_entry.py --config configs/q1.json --out out/run1

Everything that distinguishes runs — symbols, sessions, budget, fee rate, mode,
tracks, suspension events — comes from the config. No strategy branch depends on a
sample date.
"""

from __future__ import annotations

import argparse
import re
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import core
import strategy
from dataview import build_view

HERE = Path(__file__).resolve().parent
_HEX64 = re.compile(r"[0-9a-fA-F]{64}")
SCHEMA_VERSION = "research-entry-001/config/v1"


class ConfigError(core.P0):
    pass


def sha256_file(path: Path) -> str | None:
    try:
        if not path.is_file():
            return None
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 16), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def load_json(path: Path):
    if not path.is_file():
        raise ConfigError(f"input not found: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"input is not valid UTF-8: {path}: {exc}")
    except OSError as exc:
        raise ConfigError(f"input unreadable: {path}: {exc}")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"malformed json {path}: {exc}")


"""Round-2 loader rewrite: strict events, duplicate detection, per-point availability."""


from datetime import datetime, time, timedelta, timezone


def _require(cfg, key, kind=str):
    if key not in cfg:
        raise ConfigError(f"config missing field: {key}")
    value = cfg[key]
    if not isinstance(value, kind):
        raise ConfigError(f"config field {key} has wrong type")
    return value


def _parse_time(value, label):
    try:
        parsed = datetime.fromisoformat(value)
    except Exception:
        raise ConfigError(f"{label} must be an ISO-8601 timestamp with offset: {value!r}")
    if parsed.tzinfo is None:
        raise ConfigError(f"{label} must declare a timezone offset: {value!r}")
    return parsed


def _finite(value, label, *, positive=False, non_negative=False):
    try:
        number = Decimal(str(value))
    except Exception:
        raise ConfigError(f"{label} is not a number: {value!r}")
    if not number.is_finite():
        raise ConfigError(f"{label} must be finite")
    if positive and number <= 0:
        raise ConfigError(f"{label} must be positive")
    if non_negative and number < 0:
        raise ConfigError(f"{label} must be non-negative")
    return number


def _structural(fn):
    """Convert boundary structure/type failures into ConfigError, nothing wider."""
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ConfigError:
            raise
        except (KeyError, TypeError, ValueError, AttributeError, InvalidOperation) as exc:
            raise ConfigError(f"malformed configuration: {type(exc).__name__}: {exc}")
    return wrapper


@_structural
def validate_config(config: dict) -> dict:
    """Inner-structure and numeric validation, before any data access."""
    if not isinstance(config, dict):
        raise ConfigError("config must be a JSON object")
    symbols = config.get("symbols")
    if not isinstance(symbols, list) or not symbols or len(set(symbols)) != len(symbols):
        raise ConfigError("symbols must be a non-empty unique list")
    if not isinstance(config.get("data"), dict):
        raise ConfigError("config.data must be an object")
    if not isinstance(config.get("tracks"), dict):
        raise ConfigError("config.tracks must be an object")
    for name in ("signal", "execution"):
        track = config["tracks"].get(name)
        if not isinstance(track, dict):
            raise ConfigError(f"tracks.{name} must be an object")
        if track.get("available_at") != "close":
            raise ConfigError(f"unsupported price timing {track.get('available_at')!r}: "
                              f"tracks.{name}.available_at must be 'close'")
    if config["tracks"]["execution"].get("kind") != "raw":
        raise ConfigError("the execution/valuation track must be raw")
    _finite(config.get("initial_cash"), "initial_cash", positive=True)
    _finite(config.get("position_budget"), "position_budget", non_negative=True)
    rate = _finite(config.get("fee_rate"), "fee_rate", non_negative=True)
    if rate >= 1:
        raise ConfigError("fee_rate must be below 1")
    if config.get("default_direction_state") not in ("assumed_open", "unknown"):
        raise ConfigError("default_direction_state is invalid")
    if config.get("mode") not in ("per_symbol", "atomic_skip"):
        raise ConfigError("mode must be per_symbol or atomic_skip")
    return config


@_structural
def load_dataset(config: dict) -> core.Dataset:
    symbols = tuple(_require(config, "symbols", list))
    if not symbols or len(set(symbols)) != len(symbols):
        raise ConfigError("symbols must be non-empty and unique")
    state = config.get("default_direction_state")
    if state not in ("assumed_open", "unknown"):
        raise ConfigError("default_direction_state must be 'assumed_open' or 'unknown'")

    tracks_cfg = _require(config, "tracks", dict)
    signal_track = core.Track(**_require(tracks_cfg, "signal", dict))
    execution_track = core.Track(**_require(tracks_cfg, "execution", dict))
    if execution_track.kind != "raw":
        raise ConfigError("the execution/valuation track must be raw")
    if signal_track.kind not in ("raw", "back_adjusted"):
        raise ConfigError(f"unsupported signal track kind: {signal_track.kind}")
    for track in (signal_track, execution_track):
        if track.available_at != "close":
            raise ConfigError(
                f"unsupported price timing {track.available_at!r}: stage 1 only supports "
                "same-session close values; fills use the next session's open, never the same field")

    data = _require(config, "data", dict)
    kind = data.get("kind")

    if kind == "sqlite":
        if signal_track.kind != "raw":
            raise ConfigError("back_adjusted signal track is not supported for sqlite datasets")
        raw_sessions = load_json(Path(_require(data, "sessions_file")))
        sessions = raw_sessions["sessions"] if isinstance(raw_sessions, dict) else raw_sessions
    elif kind == "json":
        payload = load_json(Path(_require(data, "path")))
        sessions = payload.get("sessions")
    else:
        raise ConfigError(f"unsupported data kind: {kind}")

    if not isinstance(sessions, list) or not sessions:
        raise ConfigError("calendar must be a non-empty list")
    if sessions != sorted(sessions) or len(set(sessions)) != len(sessions):
        raise ConfigError("calendar must be sorted and unique")
    session_set = set(sessions)
    window = config.get("window")
    if window and (window.get("first"), window.get("last")) != (sessions[0], sessions[-1]):
        raise ConfigError("calendar window does not match the configured window")

    events = {}
    missing_keys = set()
    for item in config.get("events", []):
        for field in ("symbol", "session", "can_buy", "can_sell", "reason", "basis", "open_valid_at"):
            if field not in item:
                raise ConfigError(f"event missing field: {field}")
        if type(item["can_buy"]) is not bool or type(item["can_sell"]) is not bool:
            raise ConfigError("event direction flags must be booleans")
        if type(item.get("missing_bar", False)) is not bool or type(item.get("stale_ok", False)) is not bool:
            raise ConfigError("missing_bar and stale_ok must be booleans")
        if not isinstance(item["basis"], str) or not item["basis"].strip():
            raise ConfigError("event must carry a non-empty basis")
        if item["symbol"] not in symbols:
            raise ConfigError(f"event for undeclared symbol: {item['symbol']}")
        if item["session"] not in session_set:
            raise ConfigError(f"event outside the calendar: {item['symbol']} {item['session']}")
        if item["open_valid_at"] not in ("session_open", "later"):
            raise ConfigError("event.open_valid_at must be 'session_open' or 'later'")
        if item["open_valid_at"] == "later" and (item["can_buy"] or item["can_sell"]):
            raise ConfigError("an open that only becomes valid later cannot trade at the normal open")
        if item.get("missing_bar") and (item["can_buy"] or item["can_sell"]):
            raise ConfigError("a missing-bar day must be blocked in both directions")
        key = (item["symbol"], item["session"])
        if key in events:
            raise ConfigError(f"duplicate event: {key}")
        events[key] = core.Event(item["symbol"], item["session"], item["can_buy"],
                                 item["can_sell"], item["reason"], item["basis"],
                                 bool(item.get("stale_ok", False)), item["open_valid_at"],
                                 bool(item.get("missing_bar", False)))
        if item.get("missing_bar"):
            missing_keys.add(key)

    raw = {}
    if kind == "sqlite":
        db = Path(_require(data, "path"))
        try:
            connection = sqlite3_connect(db)
            try:
                placeholders = ",".join("?" for _ in symbols)
                rows = connection.execute(
                    f"SELECT symbol, session, open_milli, close_milli FROM daily "
                    f"WHERE symbol IN ({placeholders}) AND session BETWEEN ? AND ?",
                    (*symbols, sessions[0], sessions[-1])).fetchall()
            finally:
                connection.close()
        except sqlite3.Error as exc:
            raise ConfigError(f"sqlite input unusable: {exc}")
        keys = [(s, d) for s, d, _, _ in rows]
        if len(keys) != len(set(keys)):
            raise ConfigError("dataset contains duplicate (symbol, session) rows")
        for symbol, session, open_milli, close_milli in rows:
            raw[(symbol, session)] = (open_milli, close_milli)
        signal_source = None
    else:
        signal_source = None
        for row in payload.get("rows", []):
            key = (row["symbol"], row["session"])
            if key in raw:
                raise ConfigError(f"duplicate row in dataset: {key}")
            raw[key] = (row["open_milli"], row["close_milli"])

    for key in raw:
        if key in missing_keys:
            raise ConfigError(f"row present for a key declared as a missing bar: {key}")
        symbol, session = key
        if symbol not in symbols:
            raise ConfigError(f"dataset contains undeclared symbol: {symbol}")
        if session not in session_set:
            raise ConfigError(f"dataset row outside the calendar: {symbol} {session}")

    def price(value, label):
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ConfigError(f"{label} must be a strictly positive integer: {value}")
        return value

    execution, opens = {}, {}
    for (symbol, session), (open_milli, close_milli) in raw.items():
        opens.setdefault(session, {})[symbol] = price(open_milli, "open")
        execution.setdefault(session, {})[symbol] = price(close_milli, "close")

    for symbol in symbols:
        for session in sessions:
            if (symbol, session) in missing_keys:
                continue
            if symbol not in execution.get(session, {}):
                raise ConfigError(f"missing bar for {symbol} on {session} (not declared as a suspension gap)")

    if signal_track.kind == "raw":
        signal = execution
    else:
        if kind == "sqlite":
            raise ConfigError("back_adjusted signal track is not supported for sqlite datasets")
        if config.get("signal_decision_time"):
            raise ConfigError("a single global signal_decision_time is not supported: "
                              "declare a per-session rule instead")
        rule = config.get("signal_decision")
        if not isinstance(rule, dict):
            raise ConfigError("back_adjusted signal track requires a signal_decision rule")
        time_of_day = rule.get("time_of_day")
        offset = rule.get("utc_offset")
        if not isinstance(time_of_day, str) or not isinstance(offset, str):
            raise ConfigError("signal_decision needs time_of_day ('HH:MM[:SS]') and utc_offset ('+08:00')")
        try:
            _parse_time(f"{sessions[0]}T{time_of_day}{offset}", "signal_decision")
        except ConfigError:
            raise
        market_tz = timezone(timedelta(hours=8))
        close_time = time(15, 0)
        decisions = {}
        for session in sessions:
            decision = _parse_time(f"{session}T{time_of_day}{offset}", "signal_decision")
            local = decision.astimezone(market_tz)
            if local.date().isoformat() != session:
                raise ConfigError(f"signal_decision for {session} lands on another local date")
            if local.time() < close_time:
                raise ConfigError(
                    f"signal_decision for {session} is {local.time()} local, earlier than the market close")
            decisions[session] = decision
        path = data.get("signal_path")
        if not path:
            raise ConfigError("back_adjusted signal track requires data.signal_path")
        payload_sig = load_json(Path(path))
        points = {}
        for row in payload_sig.get("rows", []):
            key = (row["symbol"], row["session"])
            if key in points:
                raise ConfigError(f"duplicate signal row: {key}")
            if row["symbol"] not in symbols or row["session"] not in session_set:
                raise ConfigError(f"signal row outside the declared grid: {row['symbol']} {row['session']}")
            if "available_at" not in row:
                raise ConfigError(f"signal row lacks per-point available_at: {key}")
            if key in missing_keys:
                raise ConfigError(f"signal point on a declared missing-bar key: {key}")
            available = _parse_time(row["available_at"], f"available_at for {key}")
            if available > decisions[row["session"]]:
                raise ConfigError(f"signal point for {key} available after that session's decision time")
            points[key] = price(row["close_milli"], "signal close")

        signal_map = {}
        for (symbol, session), close_milli in points.items():
            if symbol not in symbols or session not in session_set:
                raise ConfigError(f"signal row outside the declared grid: {symbol} {session}")
            signal_map.setdefault(session, {})[symbol] = close_milli
        for symbol in symbols:
            for session in sessions:
                if (symbol, session) in missing_keys:
                    continue
                if symbol not in signal_map.get(session, {}):
                    raise ConfigError(f"back_adjusted signal track incomplete for {symbol} on {session}")
        signal = signal_map

    return core.Dataset(sessions, signal, execution, signal_track, execution_track,
                        opens, events, state, symbols)


def sqlite3_connect(path: Path):
    import sqlite3
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only = 1")
    return connection


def filter_ranking(dataset, session, ranking):
    """A declared full-day suspension never participates, even if a price is present."""
    kept = []
    for symbol in ranking:
        event = dataset.events.get((symbol, session))
        if event is not None and event.missing_bar:
            continue
        kept.append(symbol)
    return kept


def _blocked_either_end(dataset, symbol, previous_session, session):
    """A symbol fully blocked at either endpoint cannot produce a usable return."""
    for moment in (previous_session, session):
        event = dataset.events.get((symbol, moment))
        if event is None:
            continue
        if event.missing_bar or (not event.can_buy and not event.can_sell
                                 and event.open_valid_at == "session_open"):
            return True
    return False


def signals_for(dataset: core.Dataset) -> list[dict]:
    ranked = []
    for index, session in enumerate(dataset.sessions):
        if index == 0:
            ranked.append({"session": session, "ranking": []})
            continue
        previous_session = dataset.sessions[index - 1]
        previous = dataset.signal.get(previous_session, {})
        current = dataset.signal.get(session, {})
        ranking = core.rank(previous, current)
        ranking = [s for s in ranking
                   if not _blocked_either_end(dataset, s, previous_session, session)]
        ranked.append({"session": session, "ranking": ranking})
    return ranked


def simulate(config: dict, dataset: core.Dataset) -> dict:
    mode = config["mode"]
    if mode not in ("per_symbol", "atomic_skip"):
        raise ConfigError(f"unknown mode: {mode}")
    fee_rate = Decimal(str(config["fee_rate"]))
    budget = Decimal(str(config["position_budget"]))
    book = core.Book(Decimal(str(config["initial_cash"])))

    pending, active = None, None
    days = []
    budget = Decimal(str(config["position_budget"]))
    for index, session in enumerate(dataset.sessions):
        record = core.execute(book, pending, session, dataset, mode, fee_rate, budget)
        market_value, stale = core.value_positions(book, dataset, session)
        frozen = core.locked_exposure(book, dataset, session, record.get("locked", []))
        days.append({
            "session": session,
            "execution": record,
            "cash": book.cash,
            "positions": book.snapshot(),
            "market_value": market_value,
            "stale_positions": stale,
            "locked_exposure": frozen,
            "nav": book.cash + market_value,
        })

        view = build_view(dataset, index)
        from types import MappingProxyType
        pending, active = strategy.decide(view, MappingProxyType(dict(book.snapshot())), active, budget)
    return {"days": days, "pending_from": None}


def plans_for(config: dict, dataset: core.Dataset) -> dict:
    fee_rate = Decimal(str(config["fee_rate"]))
    budget = Decimal(str(config["position_budget"]))
    results = {}

    rotation = simulate(config, dataset)
    days = rotation["days"]
    trades = [leg for day in days for leg in day["execution"]["trades"]]
    results["rotation"] = {
        "days": days,
        "summary": metrics(days, len(trades),
                           sum((l["fee"] for l in trades), Decimal("0.00")),
                           sum((l["turnover"] for l in trades), Decimal("0.00"))),
        "path": [(d["session"], t["side"], t["symbol"], t["qty"], t["price_milli"])
                 for d in days for t in d["execution"]["trades"]],
    }

    zero = dict(config)
    zero["fee_rate"] = 0
    zero_days = simulate(zero, dataset)["days"]
    zero_trades = [leg for day in zero_days for leg in day["execution"]["trades"]]
    results["rotation_zero_commission"] = {
        "days": zero_days,
        "summary": metrics(zero_days, len(zero_trades), Decimal("0.00"),
                           sum((l["turnover"] for l in zero_trades), Decimal("0.00"))),
        "path": [(d["session"], t["side"], t["symbol"], t["qty"], t["price_milli"])
                 for d in zero_days for t in d["execution"]["trades"]],
    }

    for symbol in config["symbols"]:
        key = "hold_" + symbol.split(".")[-1]
        days, omitted = buy_and_hold(config, dataset, symbol, fee_rate, budget)
        if days is None:
            results.setdefault("omitted_benchmarks", {})[key] = omitted
            continue
        trades = [t for d in days for t in d["execution"]["trades"]]
        results[key] = {
            "days": days,
            "summary": metrics(days, len(trades),
                               sum((l["fee"] for l in trades), Decimal("0.00")),
                               sum((l["turnover"] for l in trades), Decimal("0.00"))),
            "path": [(d["session"], t["side"], t["symbol"], t["qty"], t["price_milli"])
                     for d in days for t in d["execution"]["trades"]],
        }

    cash_days = [{"session": s, "cash": Decimal(str(config["initial_cash"])),
                  "market_value": Decimal("0.00"), "stale_positions": [],
                  "locked_exposure": Decimal("0.00"), "nav": Decimal(str(config["initial_cash"])),
                  "positions": {}, "execution": {"status": "NO_TARGET", "trades": [], "locked": []}}
                 for s in dataset.sessions]
    results["cash_only"] = {"days": cash_days, "summary": metrics(cash_days), "path": []}
    return results


def buy_and_hold(config, dataset, symbol, fee_rate, budget):
    """Benchmark entered through the same engine; never hand-written cash."""
    sessions = dataset.sessions
    if len(sessions) < 3:
        return None, "SHORT_WINDOW"
    sizing_session, entry_session = sessions[1], sessions[2]
    price = dataset.execution.get(sizing_session, {}).get(symbol)
    if price is None:
        return None, "NO_SIZING_CLOSE"
    shares = core.shares_for(price, budget)
    if shares <= 0:
        return None, "ZERO_SHARES"
    book = core.Book(Decimal(str(config["initial_cash"])))
    days = []
    for index, session in enumerate(sessions):
        target = {symbol: shares} if session == entry_session else None
        record = core.execute(book, target, session, dataset, config.get("mode", "atomic_skip"), fee_rate, budget)
        if session == entry_session:
            if record["status"] == "SKIPPED":
                return None, f"ENTRY_BLOCKED:{record['reason']}"
            if book.quantity(symbol) != shares:
                reason = record["rejected_buys"][0]["reason"] if record.get("rejected_buys") else "ENTRY_NOT_FILLED"
                if reason == "INSUFFICIENT_CASH":
                    return None, "INSUFFICIENT_CASH_FOR_BENCHMARK"
                return None, f"ENTRY_BLOCKED:{reason}"
        market_value, stale = core.value_positions(book, dataset, session)
        locks = record.get("locked", [])
        days.append({"session": session, "execution": record, "cash": book.cash,
                     "positions": book.snapshot(), "market_value": market_value,
                     "stale_positions": stale,
                     "locked_exposure": core.locked_exposure(book, dataset, session, locks),
                     "nav": book.cash + market_value})
    return days, None


def metrics(days, trade_count=0, fees=Decimal("0.00"), turnover=Decimal("0.00")) -> dict:
    initial = days[0]["nav"] if days else Decimal("0")
    peak, worst, exposures = initial, Decimal("0.00"), []
    for day in days:
        nav = day["nav"]
        peak = max(peak, nav)
        worst = max(worst, (peak - nav) / peak)
        if nav:
            exposures.append(day["market_value"] / nav)
    end = days[-1]["nav"]
    return {
        "end_nav": end, "nav_change": end - initial,
        "max_drawdown_pct": (worst * Decimal("100")).quantize(Decimal("0.0001")),
        "trade_count": trade_count, "fees_total": fees,
        "turnover_x": (turnover / initial).quantize(Decimal("0.0001")) if initial else Decimal("0"),
        "avg_exposure": (sum(exposures, Decimal("0")) / Decimal(len(exposures))).quantize(Decimal("0.0001")) if exposures else Decimal("0"),
        "end_exposure": (days[-1]["market_value"] / end).quantize(Decimal("0.0001")) if end else Decimal("0"),
        "end_cash": days[-1]["cash"], "end_market_value": days[-1]["market_value"],
    }


def canonical(payload) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, default=str) + "\n").encode("utf-8")


@_structural
def preflight(config: dict, receipt: dict) -> None:
    """Paths and digests are validated inside the same structural boundary."""
    expected = config.get("expected")
    if not isinstance(expected, dict):
        raise ConfigError("config.expected must be an object")
    data = config.get("data")
    if not isinstance(data, dict):
        raise ConfigError("config.data must be an object")
    fields = (("path", "data_sha256", "data"),
              ("sessions_file", "sessions_sha256", "sessions"),
              ("signal_path", "signal_sha256", "signal"))
    seen = False
    for field, key, label in fields:
        if field not in data:
            continue
        declared = data[field]
        if isinstance(declared, bool) or not isinstance(declared, str) or not declared.strip():
            raise ConfigError(f"data.{field} must be a non-empty path string, not {declared!r}")
        want = expected.get(key)
        if isinstance(want, bool) or not isinstance(want, str) or not _HEX64.fullmatch(want):
            raise ConfigError(f"expected.{key} must be a 64-character hex digest")
        want = want.lower()
        digest = sha256_file(Path(declared))
        receipt["inputs"][label] = {"path": declared, "sha256": digest,
                                    "reason": None if digest else "unreadable or missing"}
        if digest is None:
            raise ConfigError(f"{label} unreadable: {declared}")
        if digest != want:
            raise ConfigError(f"{label} digest mismatch: {digest} != {want}")
        receipt["checks"].append(f"{label}_digest_matches_expected")
        seen = True
    if not seen:
        raise ConfigError("config.data declares no inputs to verify")
    receipt["checks"].append("inputs_readable_and_hashed")


def run(config_path: Path, out_dir: Path) -> dict:
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ConfigError(f"refusing to overwrite non-empty output: {out_dir}")
    receipt = {
        "schema": "research-entry-001/receipt/v1",
        "started_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "config_path": str(config_path),
        "config_sha256": None,          # filled inside the guarded block, so a failure can be logged
        "code": {"entry": sha256_file(HERE / "research_entry.py"),
                 "core": sha256_file(HERE / "core.py"),
                 "strategy": sha256_file(HERE / "strategy.py"),
                 "dataview": sha256_file(HERE / "dataview.py")},
        "inputs": {},
        "checks": [],
    }
    try:
        try:
            receipt["config_sha256"] = sha256_file(config_path)
        except OSError as exc:
            raise ConfigError(f"config unreadable: {exc}")
        if receipt["config_sha256"] is None:
            raise ConfigError(f"config unreadable: {config_path}")
        config = load_json(config_path)
        validate_config(config)
        if config.get("schema") != SCHEMA_VERSION:
            raise ConfigError(f"config schema mismatch: {config.get('schema')}")
        preflight(config, receipt)

        dataset = load_dataset(config)
        receipt["checks"].append("dataset_loaded")
        results = plans_for(config, dataset)
        receipt["checks"].append("simulation_completed")

        payload = {
            "schema": "research-entry-001/ledger/v1",
            "mode": config["mode"],
            "tracks": config["tracks"],
            "plans": {name: {"summary": plan["summary"], "path": plan["path"], "days": plan["days"]}
                      for name, plan in results.items()
                      if isinstance(plan, dict) and "summary" in plan},
            **({"omitted_benchmarks": results["omitted_benchmarks"]}
               if results.get("omitted_benchmarks") else {}),
        }
        blob = canonical(payload)
        receipt["checks"].append("ledger_written")
        receipt["finished_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        receipt["ledger_sha256"] = hashlib.sha256(blob).hexdigest()
        receipt["status"] = "ok"
        receipt["runtime_audit"] = {"note": "timestamps live only in this receipt, never in the ledger"}
    except core.P0 as exc:
        receipt["status"] = "rejected"
        receipt["error"] = {"type": type(exc).__name__, "message": str(exc)}
        receipt["finished_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "receipt.json").write_bytes(canonical(receipt))
        raise

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ledger.json").write_bytes(blob)
    (out_dir / "report.md").write_text(render_report(config, results, dataset), encoding="utf-8")
    (out_dir / "receipt.json").write_bytes(canonical(receipt))
    return {"receipt": receipt, "results": results}


def render_report(config, results, dataset) -> str:
    signal_kind = config["tracks"]["signal"]["kind"]
    exec_kind = config["tracks"]["execution"]["kind"]
    declared_events = len(config.get("events", []))
    lock_days = [d["session"] for d in results["rotation"]["days"]
                 if d.get("locked_exposure") and d["locked_exposure"] > 0]
    lines = [
        "# 本地研究运行报告（阶段 1 入口）",
        "",
        f"- 模式：`{config['mode']}`；标的：{', '.join(config['symbols'])}",
        f"- 区间：{dataset.sessions[0]} 至 {dataset.sessions[-1]}（{len(dataset.sessions)} 个交易日）",
        f"- 信号轨：`{config['tracks']['signal']['kind']}`（{config['tracks']['signal']['snapshot_version']}）",
        f"- 成交/估值轨：`{config['tracks']['execution']['kind']}`（{config['tracks']['execution']['snapshot_version']}）",
        "",
        "## 方案摘要",
        "",
        "| 方案 | 期末净值 | 变动 | 最大回撤 | 成交 | 费用 | 换手 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    omitted = results.get("omitted_benchmarks", {})
    for name, plan in results.items():
        if not isinstance(plan, dict) or "summary" not in plan:
            continue
        m = plan["summary"]
        lines.append(f"| {name} | {m['end_nav']} | {m['nav_change']} | {m['max_drawdown_pct']}% | "
                     f"{m['trade_count']} | {m['fees_total']} | {m['turnover_x']} |")

    skipped = [(d["session"], d["execution"].get("reason"), d["locked_exposure"])
               for d in results["rotation"]["days"]
               if d["execution"]["status"] == "SKIPPED" or d["execution"].get("locked")]
    if omitted:
        lines += ["", "## 基准未覆盖", ""]
        for name, reason in omitted.items():
            lines.append(f"- `{name}`：未建仓，原因 {reason}（不以其他日期或标的替代）")
    lines += ["", "## 停牌与跳过归因", ""]
    if declared_events:
        lines.append(f"本次运行声明了 {declared_events} 条方向状态；其中锁仓日 {len(lock_days)} 个。")
    if skipped:
        lines += ["| 日期 | 状态/原因 | 冻结敞口 |", "| --- | --- | --- |"]
        for session, reason, frozen in skipped:
            lines.append(f"| {session} | {reason or 'locking'} | {frozen} |")
    elif declared_events:
        lines.append("声明的事件未产生锁仓或跳过（未触及需交易的方向）。")
    else:
        lines.append("本区间未声明任何停牌或方向限制。")

    lines += ["", "## 假设与局限", "",
              f"- 信号轨口径：`{signal_kind}`（{config['tracks']['signal']['snapshot_version']}）；"
              f"成交/估值轨口径：`{exec_kind}`（{config['tracks']['execution']['snapshot_version']}）。"
              "阶段 1 未生成或追算复权因子。",
              f"- 正常开盘可交易性为{'显式声明的研究假设（assumed_open）' if config.get('default_direction_state') == 'assumed_open' else '未知即不成交'}。",
              "- 开盘价成交是模拟假设；无滑点、无冲击成本、无涨跌停/盘口验证。",
              "- 费用为每笔成交额 × 费率、逐笔 HALF_UP 到分、无最低；过户费按研究假设为 0。",
              "- T+1（当日新买不可卖）与整手约束按规则处理，不代表该日真实可成交。",
              "- 结果仅用于研究，不构成实盘建议，也不代表策略有效或严格样本外。",
              ""]
    return "\n".join(lines)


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
    print(json.dumps({"status": "ok"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
