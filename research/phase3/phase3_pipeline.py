"""Phase 3 v1: synthetic batch pipeline (weekly vs anchored biweekly top-2).

Reuses the Phase 1 engine/DataView and the Phase 2 dataset/benchmark helpers unchanged.
This module only adds: manifest freezing, cadence scheduling, batch exclusivity, the
append-only registry, the fixed summary schema and the report generated from the same
audited statistics.

No network, no historical data, no ACL changes. Formal publication is denied by
default; the temporary area only validates the architecture, never a formal batch.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESEARCH = HERE.parent
PHASE1 = RESEARCH / "phase1"
PHASE2 = RESEARCH / "phase2"
for path in (PHASE1, PHASE2):
    sys.path.insert(0, str(path))

import core                        # noqa: E402
import phase2_entry as p2          # noqa: E402
from dataview import build_view    # noqa: E402

SCHEMA_MANIFEST = "phase3.batch/v1"
SCHEMA_SUMMARY = "phase3.summary/v1"
HEX64 = re.compile(r"[0-9a-f]{64}")
CADENCES = {"weekly", "biweekly"}
REGISTRY_DIR = HERE / "registry"


class PipelineError(core.P0):
    pass


class PublishDenied(PipelineError):
    pass


class ManifestError(PipelineError):
    pass


RESERVED = {"CON", "PRN", "AUX", "NUL", *{f"COM{i}" for i in range(1, 10)},
            *{f"LPT{i}" for i in range(1, 10)}}


def sha256_file(path: Path):
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


import stat as _stat
REPARSE = getattr(_stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_link(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        attributes = getattr(path.stat(follow_symlinks=False), "st_file_attributes", 0)
        return bool(attributes & REPARSE)
    except OSError:
        return True          # unreadable component: treat as untrusted


def resolve_input(root: Path, relative: str) -> Path:
    """Check the ORIGINAL path component by component, before any resolution."""
    if not isinstance(relative, str) or not relative.strip():
        raise ManifestError("input path must be a non-empty string")
    candidate = Path(relative)
    if candidate.is_absolute() or candidate.drive:
        raise ManifestError(f"absolute input path is not allowed: {relative}")
    if ".." in candidate.parts:
        raise ManifestError(f"input path escapes the root: {relative}")
    if _is_link(root):
        raise ManifestError("approved synthetic root is a link/reparse point")
    walk = root
    for part in candidate.parts:
        walk = walk / part
        if _is_link(walk):
            raise ManifestError(f"input path uses a link/reparse point: {relative}")
    root_resolved = root.resolve()
    resolved = walk.resolve()
    if root_resolved not in resolved.parents:
        raise ManifestError(f"input path escapes the root: {relative}")
    if not resolved.is_file():
        raise ManifestError(f"input missing: {relative}")
    return resolved


def read_verified(path: Path, digest: str, label: str) -> bytes:
    """Read once, hash those exact bytes, and let only those bytes be used."""
    blob = path.read_bytes()
    actual = hashlib.sha256(blob).hexdigest()
    if actual != digest:
        raise ManifestError(f"{label} digest mismatch")
    return blob


def safe_id(value: str, label="experiment id") -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value or ""):
        raise ManifestError(f"{label} contains illegal characters: {value!r}")
    if value in (".", "..") or value.rstrip(". ") != value:
        raise ManifestError(f"{label} is not a legal name: {value!r}")
    if value.split(".")[0].upper() in RESERVED:
        raise ManifestError(f"{label} is a reserved name: {value!r}")
    return value


def parse_json_bytes(blob: bytes, label):
    try:
        text = blob.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ManifestError(f"not UTF-8: {label}: {exc}")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ManifestError(f"malformed json: {label}: {exc}")


def read_json(path: Path):
    try:
        return parse_json_bytes(path.read_bytes(), path)
    except OSError as exc:
        raise ManifestError(f"unreadable: {path}: {exc}")


def _require(condition, message):
    if not condition:
        raise ManifestError(message)


def baseline_commit(name: str, root: Path) -> tuple[str, dict]:
    """Pinned trust anchor lives in the pipeline root, never in the manifest folder."""
    pinned = HERE / "baseline.json"
    if not pinned.is_file():
        raise ManifestError("baseline.json trust anchor is missing")
    data = json.loads(pinned.read_text(encoding="utf-8"))
    if data.get("baseline") != name:
        raise ManifestError(f"baseline {name!r} is not the pinned baseline")
    commit = data.get("commit")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ManifestError("pinned commit is malformed")
    files = data.get("files")
    if not isinstance(files, dict) or not files:
        raise ManifestError("pinned import evidence is missing")
    for relative, digest in files.items():
        actual = sha256_file(RESEARCH / relative)
        if actual != digest:
            raise ManifestError(f"imported baseline file changed: {relative}")
    return commit, files


def validate_manifest(manifest, base: Path, frozen: dict | None = None):
    """Freeze-time validation: structure, shared config, paths, digests and ids."""
    _require(isinstance(manifest, dict), "manifest must be an object")
    _require(manifest.get("schema") == SCHEMA_MANIFEST,
             f"manifest schema must be {SCHEMA_MANIFEST}")
    _require(isinstance(manifest.get("question"), str) and manifest["question"].strip(),
             "question must be a non-empty string")
    _require(isinstance(manifest.get("baseline"), str) and manifest["baseline"].strip(),
             "baseline must be a non-empty string")
    dataset = manifest.get("dataset")
    _require(isinstance(dataset, dict), "dataset must be an object")
    _require(dataset.get("kind") == "synthetic", "only synthetic datasets are allowed")
    for key in ("path", "calendar_path"):
        value = dataset.get(key)
        _require(isinstance(value, str) and value.strip(),
                 f"dataset.{key} must be a non-empty path")
    for key in ("sha256", "calendar_sha256"):
        value = dataset.get(key)
        _require(isinstance(value, str) and HEX64.fullmatch(value),
                 f"dataset.{key} must be a 64-character lowercase hex digest")
    prices_path = resolve_input(base, dataset["path"])
    calendar_path = resolve_input(base, dataset["calendar_path"])
    if prices_path == calendar_path:
        raise ManifestError("price and calendar inputs must be different files")
    prices_blob = read_verified(prices_path, dataset["sha256"], "dataset.path")
    calendar_blob = read_verified(calendar_path, dataset["calendar_sha256"], "dataset.calendar_path")
    if frozen is not None:
        frozen["prices"] = prices_blob
        frozen["calendar"] = calendar_blob
    common = manifest.get("common")
    _require(isinstance(common, dict), "common must be an object")
    symbols = common.get("symbols")
    _require(isinstance(symbols, list) and len(symbols) >= 2
             and len(set(symbols)) == len(symbols), "common.symbols must be unique codes")
    window = common.get("window")
    _require(isinstance(window, dict) and {"first", "last"} <= set(window),
             "common.window must declare first and last")
    for key in ("initial_cash", "portfolio_budget", "per_symbol_budget", "fee_rate"):
        try:
            value = Decimal(str(common.get(key)))
        except Exception:
            raise ManifestError(f"common.{key} is not a number")
        _require(value.is_finite(), f"common.{key} must be finite")
    _require(Decimal(str(common["fee_rate"])) < 1, "fee_rate must be below 1")
    _require(common.get("mode") in ("per_symbol", "atomic_skip"),
             "common.mode is invalid")
    _require(isinstance(common.get("biweekly_anchor_monday"), str)
             and common["biweekly_anchor_monday"].strip(),
             "common.biweekly_anchor_monday is required")
    benchmarks = common.get("benchmarks")
    _require(isinstance(benchmarks, list) and benchmarks
             and set(benchmarks) <= {"cash", "fixed_hold"}, "common.benchmarks is invalid")
    experiments = manifest.get("experiments")
    _require(isinstance(experiments, list) and experiments, "experiments must be non-empty")
    ids = set()
    for item in experiments:
        _require(isinstance(item, dict), "each experiment must be an object")
        _require(isinstance(item.get("id"), str) and item["id"].strip(),
                 "experiment id is required")
        safe_id(item["id"])
        _require(item["id"] not in ids, f"duplicate experiment id: {item['id']}")
        ids.add(item["id"])
        _require(isinstance(item.get("strategy"), str) and item["strategy"] == "top2",
                 f"unsupported strategy: {item.get('strategy')!r}")
        _require(isinstance(item.get("cadence"), str), "cadence must be a string")
        code = item.get("expected_failure")
        if code is not None:
            _require(isinstance(code, str) and code.strip(),
                     "expected_failure must be the expected error code string")
    return manifest


def calendar_weeks(calendar):
    weeks = {}
    for session in calendar:
        weeks.setdefault(p2.week_key(session), []).append(session)
    return weeks


def _weekday(session: str) -> int:
    return datetime.strptime(session, "%Y-%m-%d").weekday()


def build_schedule(calendar, window_sessions, cadence, anchor, per_budget=None):
    """Weekly: every natural week's last registered day.

    Biweekly: natural-week pairs counted by DATE difference from the anchor Monday,
    so a fully closed week never shifts the phase (it simply skips that pair).
    """
    if cadence not in ("weekly", "biweekly"):
        raise PipelineError(f"INVALID_CADENCE: {cadence!r}")
    weeks = calendar_weeks(calendar)
    ends = {key: sessions[-1] for key, sessions in weeks.items()}
    if cadence == "weekly":
        return {ends[key] for key in ends if ends[key] in window_sessions}
    anchor_date = datetime.strptime(anchor, "%Y-%m-%d").date()
    if anchor_date.weekday() != 0:
        raise PipelineError(f"ANCHOR_NOT_MONDAY: {anchor}")
    decisions = set()
    offsets = sorted({(datetime.strptime(s, "%Y-%m-%d").date() - anchor_date).days // 7
                      for s in calendar})
    for block_start in range(0, max(offsets) + 1, 2):
        second_week = [s for s in calendar
                       if (datetime.strptime(s, "%Y-%m-%d").date() - anchor_date).days // 7
                       == block_start + 1]
        if not second_week:
            continue                      # fully closed week: skip the pair, keep the phase
        day = max(second_week)
        if day in window_sessions:
            decisions.add(day)
    return decisions


def phase2_config(manifest):
    common = manifest["common"]
    dataset = manifest["dataset"]
    base = HERE
    data_path = (base / dataset["path"]).resolve()
    calendar = read_json(base / dataset["calendar_path"])
    sessions = calendar
    start, end = sessions.index(common["window"]["first"]), sessions.index(common["window"]["last"])
    track = {"name": "synthetic-raw", "kind": "raw", "source": "synthetic",
             "snapshot_version": "v1", "available_at": "close"}
    return {
        "schema": p2.SCHEMA,
        "symbols": common["symbols"],
        "mode": common["mode"],
        "default_direction_state": "assumed_open",
        "initial_cash": common["initial_cash"],
        "portfolio_budget": common["portfolio_budget"],
        "per_symbol_budget": common["per_symbol_budget"],
        "fee_rate": common["fee_rate"],
        "calendar": calendar,
        "window": {"first": common["window"]["first"], "last": common["window"]["last"]},
        "tracks": {"signal": dict(track), "execution": dict(track)},
        "data": {"kind": "json", "path": str(data_path)},
        "expected": {"data_sha256": dataset["sha256"]},
        "events": manifest.get("events", []),
    }


def _halt_state(dataset, symbol, session):
    """An explicit suspension/late-resume mark for this symbol and session."""
    event = dataset.events.get((symbol, session))
    if event is None:
        return False, "no-event"
    if event.missing_bar or event.open_valid_at == "later":
        return True, event.reason
    if not event.can_buy and not event.can_sell:
        return True, event.reason
    return False, event.reason


def run_experiment(config, dataset, decisions, fee_rate):
    sessions = dataset.sessions
    per_budget = Decimal(str(config["per_symbol_budget"]))
    total_budget = Decimal(str(config["portfolio_budget"]))
    book = core.Book(Decimal(str(config["initial_cash"])))
    days, weekly, pending = [], None, None
    stats = {"budget_rejected_buy_legs": 0, "cash_rejected_buy_legs": 0,
             "halt_blocked_buy_legs": 0, "halt_blocked_sell_legs": 0,
             "other_blocked_legs": 0, "atomic_skipped_sessions": 0,
             "target_gap_sessions": 0, "close_budget_observations": 0,
             "close_abs_gaps": [], "close_above_budget_sessions": 0}
    reasons = {}
    for index, session in enumerate(sessions):
        before = {s: q for s, q in book.snapshot().items() if q > 0}
        record = core.execute(book, pending, session, dataset, config["mode"], fee_rate, total_budget)
        after = {s: q for s, q in book.snapshot().items() if q > 0}
        market_value, stale = core.value_positions(book, dataset, session)
        if record["status"] == "SKIPPED":
            stats["atomic_skipped_sessions"] += 1
            reasons.setdefault(session, []).append(f"SKIPPED:{record.get('reason') or 'UNKNOWN'}")
        elif pending is not None:
            locked = {item["symbol"]: item["reason"] for item in record.get("locked", [])}
            rejected = {item["symbol"]: item["reason"] for item in record.get("rejected_buys", [])}
            for symbol in sorted(set(before) | set(pending)):
                want, held = pending.get(symbol, 0), before.get(symbol, 0)
                filled = after.get(symbol, 0)
                if want < held and filled >= held:
                    halted, state_reason = _halt_state(dataset, symbol, session)
                    if halted:
                        stats["halt_blocked_sell_legs"] += 1
                        reasons.setdefault(session, []).append(
                            f"SELL_BLOCKED:{symbol}:{state_reason}")
                    else:
                        stats["other_blocked_legs"] += 1
                        reasons.setdefault(session, []).append(
                            f"SELL_BLOCKED:{symbol}:{locked.get(symbol, 'UNSELLABLE')}")
                elif want > held and filled <= held:
                    code = rejected.get(symbol)
                    if code == "BUDGET_EXCEEDED":
                        stats["budget_rejected_buy_legs"] += 1
                    elif code == "INSUFFICIENT_CASH":
                        stats["cash_rejected_buy_legs"] += 1
                    else:
                        halted, state_reason = _halt_state(dataset, symbol, session)
                        if halted:
                            stats["halt_blocked_buy_legs"] += 1
                            reasons.setdefault(session, []).append(
                                f"BUY_BLOCKED:{symbol}:{state_reason}")
                        else:
                            stats["other_blocked_legs"] += 1
                            reasons.setdefault(session, []).append(
                                f"BUY_BLOCKED:{symbol}:{code or locked.get(symbol, 'NOT_FILLED')}")
        target = dict(weekly) if weekly else {}
        actual = {s: q for s, q in after.items() if q > 0}
        wanted = {s: q for s, q in target.items() if q > 0}
        if target:
            stats["close_budget_observations"] += 1
            gap = market_value - total_budget
            stats["close_abs_gaps"].append(abs(gap))
            stats["close_above_budget_sessions"] += gap > 0
            if actual != wanted:
                stats["target_gap_sessions"] += 1
        days.append({"session": session, "execution": record, "cash": book.cash,
                     "positions": book.snapshot(), "market_value": market_value,
                     "stale_positions": stale,
                     "locked_exposure": core.locked_exposure(book, dataset, session,
                                                             record.get("locked", [])),
                     "nav": book.cash + market_value, "target": target})
        if session in decisions:
            view = build_view(dataset, index)
            weekly, ranked, notes = p2.weekly_target(view, config["symbols"], per_budget)
            if weekly is None and len(ranked) < 2:
                reasons.setdefault(session, []).append(f"INSUFFICIENT_CANDIDATES:{len(ranked)}")
        pending = None
        if weekly:
            actual = {s: q for s, q in book.snapshot().items() if q > 0}
            wanted = {s: q for s, q in weekly.items() if q > 0}
            if actual != wanted:
                pending = dict(weekly)
    gaps = stats.pop("close_abs_gaps")
    stats["mean_abs_close_budget_gap_yuan"] = (
        str((sum(gaps, Decimal("0.00")) / Decimal(len(gaps))).quantize(Decimal("0.01")))
        if gaps else None)
    stats["max_abs_close_budget_gap_yuan"] = str(max(gaps)) if gaps else None
    stats["budget_reference_yuan"] = str(total_budget)
    return {"days": days, "stats": stats, "reasons": reasons}


def metrics(days):
    peak, worst = days[0]["nav"], Decimal("0.00")
    trades = [t for d in days for t in d["execution"]["trades"]]
    for day in days:
        peak = max(peak, day["nav"])
        if peak:
            worst = max(worst, (peak - day["nav"]) / peak)
    return {"sessions": len(days), "trades": len(trades),
            "fees": str(sum((t["fee"] for t in trades), Decimal("0.00"))),
            "turnover": str(sum((t["turnover"] for t in trades), Decimal("0.00"))),
            "end_nav": str(days[-1]["nav"]),
            "max_drawdown_pct": str((worst * 100).quantize(Decimal("0.0001")))}


def canonical(payload) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, default=str) + "\n").encode("utf-8")


def exclusive_write(path: Path, blob: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    with os.fdopen(fd, "wb") as handle:
        handle.write(blob)


def new_batch_id(manifest_sha: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"p3-{stamp}-{manifest_sha[:12]}-{os.urandom(4).hex()}"


def reserve_batch(root: Path, batch_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", batch_id):
        raise PipelineError("batch id contains illegal characters")
    target = (root / batch_id).resolve()
    if root.resolve() not in target.parents:
        raise PipelineError("batch path escapes the run root")
    if target.exists():
        raise PipelineError(f"batch already exists: {batch_id}")
    target.mkdir(parents=True)
    return target


def run_batch(manifest_path: Path, temp_root: Path = None, replay_of=None) -> dict:
    """Execute one frozen manifest. Formal publication stays denied by default."""
    root = Path(temp_root).resolve() if temp_root else (HERE / "runs").resolve()
    manifest_path = manifest_path.resolve()
    manifest_blob = manifest_path.read_bytes()
    manifest = parse_json_bytes(manifest_blob, manifest_path)
    frozen = {}
    base = manifest_path.parent
    manifest = validate_manifest(manifest, base, frozen)
    commit, baseline_files = baseline_commit(manifest["baseline"], base)
    manifest_sha = hashlib.sha256(manifest_blob).hexdigest()
    batch_id = new_batch_id(manifest_sha)
    batch_dir = reserve_batch(root, batch_id)
    # the frozen sample is the verified byte stream, and the engine reads exactly it
    inputs_dir = batch_dir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    exclusive_write(inputs_dir / "prices.json", frozen["prices"])
    exclusive_write(inputs_dir / "calendar.json", frozen["calendar"])
    exclusive_write(batch_dir / "manifest.json", manifest_blob)
    dataset_config = phase2_config_from_bytes(manifest, inputs_dir)
    dataset = p2.build_dataset(dataset_config)
    config = dataset_config
    inputs = {"manifest_sha256": manifest_sha, "baseline": manifest["baseline"],
              "baseline_commit": commit, "baseline_files": baseline_files,
              "snapshot_sha256": manifest["dataset"]["sha256"],
              "calendar_sha256": manifest["dataset"]["calendar_sha256"],
              "code": {"pipeline": sha256_file(HERE / "phase3_pipeline.py"),
                       "core": sha256_file(PHASE1 / "core.py"),
                       "dataview": sha256_file(PHASE1 / "dataview.py"),
                       "phase2": sha256_file(PHASE2 / "phase2_entry.py")}}
    exclusive_write(batch_dir / "inputs.json", canonical(inputs))
    fee = Decimal(str(config["fee_rate"]))
    decisions = {}
    experiments = []
    for item in manifest["experiments"]:
        exp_dir = batch_dir / "experiments" / item["id"]
        exp_dir.mkdir(parents=True, exist_ok=True)
        exp_config = dict(config)
        exp_config["experiment"] = {"id": item["id"], "strategy": item["strategy"],
                                    "cadence": item["cadence"]}
        config_blob = canonical(exp_config)
        exclusive_write(exp_dir / "config.json", config_blob)
        config_sha = hashlib.sha256(config_blob).hexdigest()
        try:
            if item["cadence"] not in CADENCES:
                raise PipelineError(f"INVALID_CADENCE: {item['cadence']!r}")
            exp_decisions = build_schedule(config["calendar"], dataset.sessions,
                                           item["cadence"],
                                           manifest["common"]["biweekly_anchor_monday"],
                                           Decimal(str(config["per_symbol_budget"])))
            result = run_experiment(config, dataset, exp_decisions, fee)
            # compute everything (metrics, stats, serialization) before publishing anything
            summary_metrics = metrics(result["days"])
            ledger = {"schema": "phase3.ledger/v1", "experiment": item["id"],
                      "config_sha256": config_sha,
                      "decisions": sorted(exp_decisions), "days": result["days"]}
            ledger_blob = canonical(ledger)
            receipt = {"experiment": item["id"], "status": "SUCCEEDED",
                       "config_sha256": config_sha,
                       "ledger_sha256": hashlib.sha256(ledger_blob).hexdigest(),
                       "budget_reference_yuan": result["stats"]["budget_reference_yuan"],
                       "ending_cash": str(result["days"][-1]["cash"]),
                       "stats": result["stats"], "reasons": result["reasons"]}
            receipt_blob = canonical(receipt)
            entry_payload = {"id": item["id"], "status": "SUCCEEDED",
                             "cadence": item["cadence"],
                             "expected_failure": bool(item.get("expected_failure")),
                             "error": None, "config_sha256": config_sha,
                             "ledger_sha256": receipt["ledger_sha256"],
                             "receipt_path": str((exp_dir / "receipt.json").relative_to(batch_dir)),
                             "ledger_path": str((exp_dir / "ledger.json").relative_to(batch_dir)),
                             "metrics": summary_metrics,
                             "execution_stats": result["stats"],
                             "deviation": {"target_gap_sessions": result["stats"]["target_gap_sessions"],
                                           "budget_reference_yuan": result["stats"]["budget_reference_yuan"],
                                           "close_budget_observations": result["stats"]["close_budget_observations"],
                                           "mean_abs_close_budget_gap_yuan":
                                               result["stats"]["mean_abs_close_budget_gap_yuan"],
                                           "max_abs_close_budget_gap_yuan":
                                               result["stats"]["max_abs_close_budget_gap_yuan"],
                                           "close_above_budget_sessions":
                                               result["stats"]["close_above_budget_sessions"]}}
            canonical(entry_payload)          # must serialize before we claim success
        except core.P0 as exc:
            code = str(exc).split(":", 1)[0].strip() or "FAILED"
            receipt = {"experiment": item["id"], "status": "FAILED",
                       "config_sha256": config_sha,
                       "error": {"code": code, "message": str(exc)}}
            exclusive_write(exp_dir / "receipt.json", canonical(receipt))
            experiments.append({"id": item["id"], "status": "FAILED",
                                "cadence": item["cadence"],
                                "expected_failure": bool(item.get("expected_failure")),
                                "error": receipt["error"], "config_sha256": config_sha,
                                "ledger_sha256": None,
                                "receipt_path": str((exp_dir / "receipt.json").relative_to(batch_dir)),
                                "ledger_path": None, "metrics": None,
                                "execution_stats": None, "deviation": None})
        except Exception as exc:
            error = {"code": f"RUNTIME_ERROR:{type(exc).__name__}", "message": str(exc)}
            receipt = {"experiment": item["id"], "status": "FAILED",
                       "config_sha256": config_sha, "error": error}
            exclusive_write(exp_dir / "receipt.json", canonical(receipt))
            experiments.append({"id": item["id"], "status": "FAILED",
                                "cadence": item["cadence"],
                                "expected_failure": bool(item.get("expected_failure")),
                                "error": error, "config_sha256": config_sha,
                                "ledger_sha256": None,
                                "receipt_path": str((exp_dir / "receipt.json").relative_to(batch_dir)),
                                "ledger_path": None, "metrics": None,
                                "execution_stats": None, "deviation": None})
        else:
            # publication is I/O, not part of the simulation: a write failure must
            # propagate instead of being recorded as a failed experiment
            decisions[item["id"]] = sorted(exp_decisions)
            exclusive_write(exp_dir / "ledger.json", ledger_blob)
            exclusive_write(exp_dir / "receipt.json", receipt_blob)
            experiments.append(entry_payload)
    benchmarks = []
    if "fixed_hold" in manifest["common"]["benchmarks"]:
        days, omission = p2.run_fixed_hold(config, dataset, fee)
        bench_dir = batch_dir / "benchmarks" / "fixed_hold"
        bench_dir.mkdir(parents=True, exist_ok=True)
        if days is None:
            exclusive_write(bench_dir / "receipt.json", canonical(
                {"benchmark": "fixed_hold", "status": "OMITTED",
                 "error": {"code": "OMITTED", "message": omission}}))
            benchmarks.append({"id": "fixed_hold", "status": "OMITTED", "cadence": None,
                               "expected_failure": False, "error": {"code": "OMITTED",
                                                                    "message": omission},
                               "config_sha256": hashlib.sha256(canonical(config)).hexdigest(),
                               "ledger_sha256": None,
                               "receipt_path": str((bench_dir / "receipt.json").relative_to(batch_dir)),
                               "ledger_path": None, "metrics": None,
                               "execution_stats": None, "deviation": None})
        else:
            blob = canonical({"schema": "phase3.ledger/v1", "benchmark": "fixed_hold", "days": days})
            exclusive_write(bench_dir / "ledger.json", blob)
            receipt = {"benchmark": "fixed_hold", "status": "SUCCEEDED",
                       "ledger_sha256": hashlib.sha256(blob).hexdigest(),
                       "ending_cash": str(days[-1]["cash"]),
                       "budget_reference_yuan": str(Decimal(str(config["portfolio_budget"])))}
            exclusive_write(bench_dir / "receipt.json", canonical(receipt))
            benchmarks.append({"id": "fixed_hold", "status": "SUCCEEDED", "cadence": None,
                               "expected_failure": False, "error": None,
                               "config_sha256": hashlib.sha256(canonical(config)).hexdigest(),
                               "ledger_sha256": receipt["ledger_sha256"],
                               "receipt_path": str((bench_dir / "receipt.json").relative_to(batch_dir)),
                               "ledger_path": str((bench_dir / "ledger.json").relative_to(batch_dir)),
                               "metrics": metrics(days), "execution_stats": None, "deviation": None})
    if "cash" in manifest["common"]["benchmarks"]:
        cash_days = [{"session": s, "nav": Decimal(str(config["initial_cash"])),
                      "market_value": Decimal("0.00"), "cash": Decimal(str(config["initial_cash"])),
                      "positions": {}, "execution": {"status": "NO_TARGET", "trades": [], "locked": []}}
                     for s in dataset.sessions]
        cash_dir = batch_dir / "benchmarks" / "cash"
        cash_dir.mkdir(parents=True, exist_ok=True)
        blob = canonical({"schema": "phase3.ledger/v1", "benchmark": "cash", "days": cash_days})
        exclusive_write(cash_dir / "ledger.json", blob)
        receipt = {"benchmark": "cash", "status": "SUCCEEDED",
                   "ledger_sha256": hashlib.sha256(blob).hexdigest(),
                   "ending_cash": str(config["initial_cash"])}
        exclusive_write(cash_dir / "receipt.json", canonical(receipt))
        benchmarks.append({"id": "cash", "status": "SUCCEEDED", "cadence": None,
                           "expected_failure": False, "error": None,
                           "config_sha256": hashlib.sha256(canonical(config)).hexdigest(),
                           "ledger_sha256": receipt["ledger_sha256"],
                           "receipt_path": str((cash_dir / "receipt.json").relative_to(batch_dir)),
                           "ledger_path": str((cash_dir / "ledger.json").relative_to(batch_dir)),
                           "metrics": metrics(cash_days), "execution_stats": None, "deviation": None})
    failures = [e for e in experiments if e["status"] == "FAILED"]
    expected_codes = {item["id"]: item.get("expected_failure")
                      for item in manifest["experiments"]}
    wrong_code = [e for e in failures if e["expected_failure"]
                  and e["error"]["code"] != expected_codes.get(e["id"])]
    surprise = [e for e in experiments if e["expected_failure"] and e["status"] != "FAILED"]
    unexpected = [e for e in failures if not e["expected_failure"]]
    if unexpected or surprise or wrong_code:
        status = "FAILED"
    elif failures:
        status = "COMPLETED_WITH_FAILURES"
    else:
        status = "COMPLETED"
    summary = {"schema": SCHEMA_SUMMARY, "batch_id": batch_id, "status": status,
               "manifest_sha256": manifest_sha, "baseline_commit": commit,
               "snapshot_sha256": inputs["snapshot_sha256"],
               "calendar_sha256": inputs["calendar_sha256"],
               "replay_of": replay_of, "experiments": experiments, "benchmarks": benchmarks}
    validate_summary(summary)
    exclusive_write(batch_dir / "summary.json", canonical(summary))
    exclusive_write(batch_dir / "report.md",
                    render_report(summary, manifest, decisions).encode("utf-8"))
    integrity = build_integrity(batch_dir)
    integrity_blob = canonical(integrity)
    exclusive_write(batch_dir / "integrity.json", integrity_blob)
    registry_dir = root / "registry"
    entry = {"batch_id": batch_id, "manifest_sha256": manifest_sha, "status": status,
             "replay_of": replay_of, "sealed": False, "scope": "local-test-unsealed",
             "summary_path": str((batch_dir / "summary.json").relative_to(root)),
             "integrity_sha256": hashlib.sha256(integrity_blob).hexdigest(),
             "artifacts": len(integrity["artifacts"])}
    publish_registry_entry(registry_dir / f"{batch_id}.json", canonical(entry))
    summary["integrity_sha256"] = hashlib.sha256(integrity_blob).hexdigest()
    return summary


def phase2_config_from_bytes(manifest, inputs_dir: Path):
    """Config that points at the frozen, verified bytes - never at the source again."""
    common = manifest["common"]
    track = {"name": "synthetic-raw", "kind": "raw", "source": "synthetic",
             "snapshot_version": "v1", "available_at": "close"}
    calendar = json.loads((inputs_dir / "calendar.json").read_text(encoding="utf-8"))
    return {
        "schema": p2.SCHEMA, "symbols": common["symbols"], "mode": common["mode"],
        "default_direction_state": "assumed_open",
        "initial_cash": common["initial_cash"], "portfolio_budget": common["portfolio_budget"],
        "per_symbol_budget": common["per_symbol_budget"], "fee_rate": common["fee_rate"],
        "calendar": calendar,
        "window": {"first": common["window"]["first"], "last": common["window"]["last"]},
        "tracks": {"signal": dict(track), "execution": dict(track)},
        "data": {"kind": "json", "path": str(inputs_dir / "prices.json")},
        "expected": {"data_sha256": manifest["dataset"]["sha256"]},
        "events": manifest.get("events", []),
    }


def publish_registry_entry(path: Path, blob: bytes):
    """Publish with a hard link: creation is atomic and never replaces an entry.

    ``os.link`` fails when the destination exists, so a racing writer can never
    overwrite a registered batch. If the platform cannot hard-link, registration is
    refused rather than degraded to exists+replace.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + os.urandom(4).hex())
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            raise PipelineError(f"registry entry already exists: {path.name}")
        except OSError as exc:
            raise PipelineError(f"atomic registry publication unsupported: {exc}")
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _digest_or_none(value, label):
    _require(value is None or (isinstance(value, str) and HEX64.fullmatch(value)),
             f"{label} must be a 64-hex digest or null")


def _relative_path(value, label):
    _require(isinstance(value, str) and value.strip(), f"{label} must be a path string")
    candidate = Path(value)
    _require(not candidate.is_absolute() and ".." not in candidate.parts,
             f"{label} must be a relative path inside the batch")
    return value


DECIMAL = re.compile(r"-?\d+(\.\d+)?")


def validate_summary(summary):
    """Machine-checkable contract for the fixed summary schema."""
    _require(isinstance(summary, dict), "summary must be an object")
    _require(summary.get("schema") == SCHEMA_SUMMARY, "summary schema is wrong")
    _require(isinstance(summary.get("batch_id"), str)
             and re.fullmatch(r"[A-Za-z0-9._-]+", summary["batch_id"]),
             "summary.batch_id is invalid")
    _require(summary.get("status") in ("COMPLETED", "COMPLETED_WITH_FAILURES", "FAILED"),
             "summary.status invalid")
    _require(isinstance(summary.get("baseline_commit"), str)
             and re.fullmatch(r"[0-9a-f]{40}", summary["baseline_commit"]),
             "summary.baseline_commit must be a 40-hex commit")
    for key in ("manifest_sha256", "snapshot_sha256", "calendar_sha256"):
        _require(isinstance(summary.get(key), str) and HEX64.fullmatch(summary[key]),
                 f"summary.{key} must be a 64-hex digest")
    _require(summary.get("replay_of") is None
             or (isinstance(summary["replay_of"], str)
                 and re.fullmatch(r"[A-Za-z0-9._-]+", summary["replay_of"])),
             "summary.replay_of is invalid")
    experiments = summary.get("experiments")
    _require(isinstance(experiments, list) and experiments, "summary.experiments must be a list")
    for exp in experiments:
        _require(isinstance(exp, dict), "experiment entry must be an object")
        _require(isinstance(exp.get("id"), str) and exp["id"], "experiment.id missing")
        _require(exp.get("status") in ("SUCCEEDED", "FAILED"), "experiment.status invalid")
        _require(isinstance(exp.get("expected_failure"), bool),
                 "experiment.expected_failure must be boolean in the summary")
        _require(isinstance(exp.get("cadence"), str), "experiment.cadence missing")
        _require(isinstance(exp.get("config_sha256"), str)
                 and HEX64.fullmatch(exp["config_sha256"]), "experiment.config_sha256 invalid")
        _digest_or_none(exp.get("ledger_sha256"), "experiment.ledger_sha256")
        _relative_path(exp.get("receipt_path"), "experiment.receipt_path")
        if exp.get("ledger_path") is not None:
            _relative_path(exp["ledger_path"], "experiment.ledger_path")
        if exp["status"] == "FAILED":
            _require(exp.get("error") is None or isinstance(exp["error"], dict),
                     "failed experiment error must be an object or null")
            _require(isinstance(exp.get("error"), dict)
                     and isinstance(exp["error"].get("code"), str) and exp["error"]["code"],
                     "failed experiment needs an error code")
            _require(isinstance(exp["error"].get("message"), str),
                     "failed experiment needs an error message")
            _require(exp.get("metrics") is None, "failed experiment must not carry metrics")
            _require(exp.get("execution_stats") is None,
                     "failed experiment must not carry execution stats")
            _require(exp.get("deviation") is None, "failed experiment must not carry deviation")
            _require(exp.get("ledger_sha256") is None and exp.get("ledger_path") is None,
                     "failed experiment must not claim a ledger")
        else:
            _require(exp.get("error") is None, "succeeded experiment must not carry an error")
            metrics = exp.get("metrics")
            _require(isinstance(metrics, dict), "succeeded experiment needs metrics")
            for key in ("sessions", "trades"):
                _require(isinstance(metrics.get(key), int) and not isinstance(metrics[key], bool)
                         and metrics[key] >= 0, f"metrics.{key} must be a non-negative int")
            for key in ("fees", "turnover", "end_nav", "max_drawdown_pct"):
                _require(isinstance(metrics.get(key), str)
                         and DECIMAL.fullmatch(metrics[key]), f"metrics.{key} must be a decimal string")
            _require(exp.get("ledger_sha256") is not None and exp.get("ledger_path") is not None,
                     "succeeded experiment needs a ledger")
            stats = exp.get("execution_stats")
            _require(isinstance(stats, dict), "succeeded experiment needs execution_stats")
            for key in ("budget_rejected_buy_legs", "cash_rejected_buy_legs",
                        "halt_blocked_buy_legs", "halt_blocked_sell_legs",
                        "other_blocked_legs", "atomic_skipped_sessions"):
                _require(isinstance(stats.get(key), int) and not isinstance(stats[key], bool),
                         f"execution_stats.{key} must be an int")
            deviation = exp.get("deviation")
            _require(isinstance(deviation, dict), "succeeded experiment needs deviation")
            _require(isinstance(deviation.get("target_gap_sessions"), int),
                     "deviation.target_gap_sessions must be an int")
            _require(isinstance(deviation.get("close_budget_observations"), int),
                     "deviation.close_budget_observations must be an int")
            _require(isinstance(deviation.get("budget_reference_yuan"), str)
                     and DECIMAL.fullmatch(deviation["budget_reference_yuan"]),
                     "deviation.budget_reference_yuan must be a decimal string")
            _require(isinstance(deviation.get("close_above_budget_sessions"), int)
                     and not isinstance(deviation["close_above_budget_sessions"], bool)
                     and deviation["close_above_budget_sessions"] >= 0,
                     "deviation.close_above_budget_sessions must be a non-negative int")
            for key in ("mean_abs_close_budget_gap_yuan", "max_abs_close_budget_gap_yuan"):
                value = deviation.get(key)
                _require(value is None or (isinstance(value, str) and DECIMAL.fullmatch(value)),
                         f"deviation.{key} must be a decimal string or null")
            _require(deviation["target_gap_sessions"] <= deviation["close_budget_observations"],
                     "deviation.target_gap_sessions cannot exceed observations")
    benchmarks = summary.get("benchmarks")
    _require(isinstance(benchmarks, list), "summary.benchmarks must be a list")
    for bench in benchmarks:
        _require(isinstance(bench, dict), "benchmark entry must be an object")
        _require(isinstance(bench.get("id"), str) and bench["id"], "benchmark.id missing")
        _require(bench.get("status") in ("SUCCEEDED", "OMITTED"), "benchmark.status invalid")
        _require(isinstance(bench.get("expected_failure"), bool),
                 "benchmark.expected_failure must be boolean")
        _require(isinstance(bench.get("config_sha256"), str)
                 and HEX64.fullmatch(bench["config_sha256"]), "benchmark.config_sha256 invalid")
        _digest_or_none(bench.get("ledger_sha256"), "benchmark.ledger_sha256")
        if bench["status"] == "OMITTED":
            _require(isinstance(bench.get("error"), dict) and bench["error"].get("code"),
                     "omitted benchmark needs an error code")
            _require(bench.get("metrics") is None, "omitted benchmark must not carry metrics")
            _require(bench.get("ledger_sha256") is None and bench.get("ledger_path") is None,
                     "omitted benchmark must not claim a ledger")
        else:
            _require(isinstance(bench.get("metrics"), dict), "succeeded benchmark needs metrics")
            for key in ("sessions", "trades"):
                _require(isinstance(bench["metrics"].get(key), int)
                         and not isinstance(bench["metrics"][key], bool),
                         f"benchmark metrics.{key} must be an int")
            for key in ("fees", "turnover", "end_nav", "max_drawdown_pct"):
                _require(isinstance(bench["metrics"].get(key), str)
                         and DECIMAL.fullmatch(bench["metrics"][key]),
                         f"benchmark metrics.{key} must be a decimal string")
            _require(bench.get("ledger_sha256") is not None,
                     "succeeded benchmark needs a ledger digest")
            _relative_path(bench.get("ledger_path"), "benchmark.ledger_path")
            _require(isinstance(bench.get("receipt_path"), str)
                     and bench["receipt_path"].strip(),
                     "succeeded benchmark needs a receipt path")
            _relative_path(bench["receipt_path"], "benchmark.receipt_path")
    succeeded = [e for e in experiments if e["status"] == "SUCCEEDED"]
    failed = [e for e in experiments if e["status"] == "FAILED"]
    if summary["status"] == "COMPLETED":
        _require(not failed, "COMPLETED batch cannot contain failures")
    elif summary["status"] == "COMPLETED_WITH_FAILURES":
        _require(succeeded and failed, "COMPLETED_WITH_FAILURES needs both outcomes")


ARTIFACT_NAMES = ("manifest.json", "inputs.json", "summary.json", "report.md",
                  "inputs/prices.json", "inputs/calendar.json")


def collect_artifacts(batch_dir: Path):
    """Every file in the batch except the integrity manifest itself.

    The set is derived by scanning the tree, so an unexpected extra file is part of
    the comparison instead of being silently ignored.
    """
    artifacts = {}
    for path in sorted(batch_dir.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(batch_dir).as_posix()
        if relative == "integrity.json":
            continue
        digest = sha256_file(path)
        if digest is None:
            raise PipelineError(f"artifact unreadable while sealing: {relative}")
        artifacts[relative] = digest
    return artifacts


def build_integrity(batch_dir: Path):
    return {"schema": "phase3.integrity/v1", "batch_id": batch_dir.name,
            "artifacts": collect_artifacts(batch_dir)}


def verify_batch(batch_dir: Path, registry_dir: Path, expected_integrity_sha=None):
    """Independent re-read: content check plus binding to an outside trusted digest."""
    batch_dir = Path(batch_dir).resolve()
    manifest_path = batch_dir / "integrity.json"
    if not manifest_path.is_file():
        raise PipelineError("integrity manifest missing")
    integrity_blob = manifest_path.read_bytes()
    integrity_digest = hashlib.sha256(integrity_blob).hexdigest()
    if expected_integrity_sha is not None and integrity_digest != expected_integrity_sha:
        raise PipelineError("integrity manifest does not match the trusted digest")
    integrity = parse_json_bytes(integrity_blob, manifest_path)
    _require(integrity.get("schema") == "phase3.integrity/v1", "integrity schema is wrong")
    _require(integrity.get("batch_id") == batch_dir.name, "integrity batch id mismatch")
    artifacts = integrity.get("artifacts")
    _require(isinstance(artifacts, dict) and artifacts, "integrity artifacts are missing")
    present = collect_artifacts(batch_dir)
    if set(present) != set(artifacts):
        missing = sorted(set(artifacts) - set(present))
        extra = sorted(set(present) - set(artifacts))
        raise PipelineError(f"artifact set changed; missing={missing} extra={extra}")
    for relative, digest in artifacts.items():
        if present[relative] != digest:
            raise PipelineError(f"artifact tampered: {relative}")
    entry_path = Path(registry_dir).resolve() / f"{batch_dir.name}.json"
    if not entry_path.is_file():
        raise PipelineError("registry entry missing")
    entry = parse_json_bytes(entry_path.read_bytes(), entry_path)
    _require(entry.get("integrity_sha256") == integrity_digest,
             "registry entry is not bound to this integrity manifest")
    _require(entry.get("batch_id") == batch_dir.name, "registry entry batch id mismatch")
    # The registry is not allowed to author business facts: they must match the hashed
    # artifacts, so editing a registry field alone is detected.
    summary = parse_json_bytes((batch_dir / "summary.json").read_bytes(), "summary.json")
    inputs = parse_json_bytes((batch_dir / "inputs.json").read_bytes(), "inputs.json")
    _require(entry.get("status") == summary.get("status"),
             "registry status disagrees with the hashed summary")
    _require(entry.get("manifest_sha256") == summary.get("manifest_sha256") ==
             inputs.get("manifest_sha256"),
             "registry manifest digest disagrees with the hashed artifacts")
    _require(entry.get("replay_of") == summary.get("replay_of"),
             "registry replay_of disagrees with the hashed summary")
    _require(entry.get("artifacts") == len(artifacts),
             "registry artifact count disagrees with the integrity manifest")
    declared_summary = entry.get("summary_path")
    _require(isinstance(declared_summary, str) and declared_summary, "registry summary_path missing")
    _require(Path(declared_summary).name == "summary.json", "registry summary_path is not summary.json")
    return {"batch_id": batch_dir.name, "integrity_sha256": integrity_digest,
            "artifacts": len(artifacts), "status": summary["status"], "verified": True}


def render_report(summary, manifest, decisions):
    lines = ["# Phase 3 · 合成批跑报告", "",
             f"- 批次：{summary['batch_id']}（{summary['status']}）",
             f"- 问题：{manifest['question']}",
             f"- 基线：{summary['baseline_commit']}",
             f"- 数据摘要：{summary['snapshot_sha256'][:16]}…；日历摘要：{summary['calendar_sha256'][:16]}…",
             "", "## 实验", "",
             "| 实验 | 状态 | 频率 | 决策数 | 交易 | 费用 | 期末净值 | 最大回撤 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for exp in summary["experiments"]:
        m = exp["metrics"] or {}
        lines.append(f"| {exp['id']} | {exp['status']} | {exp['cadence']} | "
                     f"{len(decisions.get(exp['id'], []))} | {m.get('trades', '')} | "
                     f"{m.get('fees', '')} | {m.get('end_nav', '')} | {m.get('max_drawdown_pct', '')} |")
    lines += ["", "## 对照", ""]
    for bench in summary["benchmarks"]:
        m = bench["metrics"] or {}
        detail = bench["error"]["message"] if bench["error"] else m.get("end_nav", "")
        lines.append(f"- {bench['id']}：{bench['status']} {detail}")
    lines += ["", "## 拒单与偏离", ""]
    for exp in summary["experiments"]:
        if exp["status"] != "SUCCEEDED":
            continue
        s, d = exp["execution_stats"], exp["deviation"]
        lines.append(f"- {exp['id']}：预算拒买 {s['budget_rejected_buy_legs']}、现金拒买 "
                     f"{s['cash_rejected_buy_legs']}、停牌拦买 {s['halt_blocked_buy_legs']}、"
                     f"停牌拦卖 {s['halt_blocked_sell_legs']}、其他阻塞 {s['other_blocked_legs']}、"
                     f"整组跳过 {s['atomic_skipped_sessions']}；目标偏离 {d['target_gap_sessions']} 日，"
                     f"收盘偏离均值 {d['mean_abs_close_budget_gap_yuan']} 元、最大 "
                     f"{d['max_abs_close_budget_gap_yuan']} 元（预算 {d['budget_reference_yuan']} 元）。")
    lines += ["", "## 状态说明", ""]
    if summary["status"] == "COMPLETED_WITH_FAILURES":
        lines.append("- 批次包含预期失败的实验，其余结果有效，因此为 COMPLETED_WITH_FAILURES。")
    elif summary["status"] == "FAILED":
        lines.append("- 存在非预期失败或预期失败未复现，整批验收失败。")
    else:
        lines.append("- 全部实验成功。")
    lines += ["", "- 本批为合成输入；未读取历史数据，未联网，临时区结果不构成正式批次。", ""]
    return "\n".join(lines)


def publish(batch_dir: Path, registry_dir: Path):
    """Formal publication. Denied by default until the real ACL boundary is verified."""
    raise PublishDenied(
        "formal publication is disabled: execution and archive identities are not separated "
        "in this environment, so a batch would be overwritable by the executor")
    
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--temp-root", type=Path, default=None)
    parser.add_argument("--replay-of", default=None)
    parser.add_argument("--verify", type=Path, default=None)
    parser.add_argument("--registry", type=Path, default=None)
    parser.add_argument("--expected-integrity", default=None)
    args = parser.parse_args(argv)
    if args.verify is not None:
        registry = args.registry or (args.verify.parent / "registry")
        try:
            report = verify_batch(args.verify, registry, args.expected_integrity)
        except core.P0 as exc:
            print(f"verify failed: {exc}", file=sys.stderr)
            return 3
        print(json.dumps(report))
        return 0
    if args.manifest is None or args.temp_root is None:
        parser.error("--manifest and --temp-root are required unless --verify is used")
    try:
        summary = run_batch(args.manifest, args.temp_root, args.replay_of)
    except core.P0 as exc:
        print(f"P0: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"batch_id": summary["batch_id"], "status": summary["status"],
                      "integrity_sha256": summary.get("integrity_sha256")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
