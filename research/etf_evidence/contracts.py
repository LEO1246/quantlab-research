"""Daily open-trading status and the IS/OOS sealing contract (synthetic only).

Trading status is fail-closed: a price bar alone never proves that both directions
were tradable at the open. The sealing module only models a persisted single-use
authorisation and path rejection; it does not establish OS-level isolation.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path


class ContractError(Exception):
    pass


@dataclass(frozen=True)
class OpenStatus:
    symbol: str
    session: str
    can_buy: bool
    can_sell: bool
    state: str              # OPEN | HALTED | LATE_RESUME | LIMIT_UP | LIMIT_DOWN | UNKNOWN
    basis: str              # open_evidence | conservative_synthetic | none
    evidence_id: str | None = None
    research_assumption: bool = False

    def validate(self):
        if self.state not in ("OPEN", "HALTED", "LATE_RESUME", "LIMIT_UP",
                              "LIMIT_DOWN", "UNKNOWN"):
            raise ContractError(f"unknown state: {self.state}")
        if self.state in ("HALTED", "LATE_RESUME", "UNKNOWN") and (self.can_buy or self.can_sell):
            raise ContractError(f"{self.state} must block both directions")
        if self.state == "LIMIT_UP" and (self.can_buy or not self.can_sell):
            raise ContractError("one-price limit up blocks buying only")
        if self.state == "LIMIT_DOWN" and (self.can_sell or not self.can_buy):
            raise ContractError("one-price limit down blocks selling only")
        if self.state == "OPEN" and not (self.can_buy and self.can_sell):
            raise ContractError("OPEN must allow both directions")
        if self.state in ("HALTED", "LATE_RESUME") and not self.evidence_id:
            raise ContractError("halt/late-resume needs an evidence id")
        if self.state in ("LIMIT_UP", "LIMIT_DOWN") and self.basis != "open_evidence":
            raise ContractError(
                "one-price limit needs open-level evidence; a close-derived guess is not enough")
        return self


def _require_evidence(label, evidence):
    if not isinstance(evidence, dict):
        raise ContractError(f"{label} evidence is missing")
    for key in ("source", "as_of", "evidence_id"):
        if not evidence.get(key):
            raise ContractError(f"{label} evidence missing {key}")
    return evidence


def _local_time(value):
    from datetime import datetime
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ContractError(f"bad evidence timestamp: {value!r}: {exc}")


def _quote_is_usable(quote, symbol, session):
    """The snapshot must be for this security and session, at or before the open cut-off."""
    if quote.get("symbol") not in (None, symbol):
        return False
    moment = _local_time(quote["as_of"])
    if moment.date().isoformat() != session:
        return False
    cutoff = _local_time(f"{session}T09:30:00+08:00")
    return moment <= cutoff


def trading_status(symbol, session, *, halt_evidence=None, late_resume_evidence=None,
                   open_quote=None, limit_rule=None, open_bar=None, tick=Decimal("0.01")):
    """Directional status from explicit open-time evidence.

    * ``open_quote`` is an approved open snapshot (bid/ask, source, timestamp).
    * ``limit_rule`` carries the official upper/lower prices, the applicable rule and
      the evidence id; integer-tick comparison uses Decimal, not floats.
    * a bare price bar is not evidence and yields UNKNOWN (both directions blocked).
    """
    if open_bar is not None and not open_quote:
        # a bare bar (even an identical high/low) is not open-time tradability evidence
        return OpenStatus(symbol, session, False, False, "UNKNOWN", "none").validate()
    if halt_evidence:
        _require_evidence("halt", halt_evidence)
        return OpenStatus(symbol, session, False, False, "HALTED", "open_evidence",
                          halt_evidence["evidence_id"]).validate()
    if late_resume_evidence:
        _require_evidence("late resume", late_resume_evidence)
        return OpenStatus(symbol, session, False, False, "LATE_RESUME", "open_evidence",
                          late_resume_evidence["evidence_id"]).validate()
    if not open_quote:
        return OpenStatus(symbol, session, False, False, "UNKNOWN", "none").validate()
    _require_evidence("open quote", open_quote)
    if "bid" not in open_quote or "ask" not in open_quote:
        return OpenStatus(symbol, session, False, False, "UNKNOWN", "none").validate()
    if not _quote_is_usable(open_quote, symbol, session):
        return OpenStatus(symbol, session, False, False, "UNKNOWN", "none").validate()
    if limit_rule is not None:
        _require_evidence("limit rule", limit_rule)
        for key in ("upper", "lower", "rule_id", "rule_version"):
            if key not in limit_rule:
                raise ContractError(f"limit rule missing {key}")
        if _local_time(limit_rule["as_of"]) > _local_time(open_quote["as_of"]):
            raise ContractError("limit rule was not knowable when the snapshot was taken")
        upper = Decimal(str(limit_rule["upper"]))
        lower = Decimal(str(limit_rule["lower"]))
        bid, ask = Decimal(str(open_quote["bid"])), Decimal(str(open_quote["ask"]))
        if bid == ask == upper:
            return OpenStatus(symbol, session, False, True, "LIMIT_UP", "open_evidence",
                              limit_rule["evidence_id"]).validate()
        if bid == ask == lower:
            return OpenStatus(symbol, session, True, False, "LIMIT_DOWN", "open_evidence",
                              limit_rule["evidence_id"]).validate()
    return OpenStatus(symbol, session, True, True, "OPEN", "open_evidence",
                      open_quote["evidence_id"]).validate()


def close_only_limit_claim(close_bar, limit_pct, prev_close):
    """A close-derived one-price pattern is a research assumption, not open knowledge."""
    if limit_pct is None or prev_close is None:
        return None
    upper = Decimal(str(prev_close)) * (1 + Decimal(str(limit_pct)))
    if Decimal(str(close_bar["high"])) == Decimal(str(close_bar["low"])) == upper:
        return OpenStatus("", "", False, True, "LIMIT_UP", "conservative_synthetic",
                          "close-only", research_assumption=True)
    return None


class SealedStore:
    """Persisted single-use evaluation authorisation over a synthetic IS/OOS partition.

    State lives on disk, so a fresh object cannot reissue a consumed ticket. No real
    permission boundary exists here; ``claim_isolated`` always refuses.
    """

    TOKEN = "synthetic-evaluator"

    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.state_path = self.root / "_auth" / "state.json"

    def _digest(self, path: Path):
        if not path.is_file():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def manifest(self):
        """IS/OOS partition with non-overlapping dates and bound digests.

        Digests are null when a panel is absent (synthetic contract tests may use an
        empty store); a real deployment must provide both inputs.
        """
        is_panel = self.root / "is" / "panel.json"
        oos_panel = self.root / "oos" / "panel.json"
        manifest = {
            "is": {"path": "is/panel.json", "first": "2025-01-01", "last": "2025-06-30",
                   "sha256": self._digest(is_panel)},
            "oos": {"path": "oos/panel.json", "first": "2025-07-01", "last": "2025-12-31",
                    "sha256": self._digest(oos_panel)},
        }
        if manifest["is"]["last"] >= manifest["oos"]["first"]:
            raise ContractError("IS and OOS date ranges overlap")
        return manifest

    def _state(self):
        if not self.state_path.is_file():
            return {"ticket": "ISSUED", "consumed": False}
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def _write_state(self, state):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(self.state_path)

    def _resolve(self, relative: str, area: str) -> Path:
        if not isinstance(relative, str) or not relative.strip():
            raise ContractError("path must be a non-empty string")
        if Path(relative).is_absolute() or ".." in Path(relative).parts:
            raise ContractError(f"path escapes the store: {relative}")
        allowed = (self.root / area).resolve()
        target = (self.root / relative).resolve()
        if allowed not in target.parents:
            raise ContractError(f"path is outside the {area} partition: {relative}")
        return target

    def read_is(self, relative: str = "is/panel.json") -> bytes:
        return self._resolve(relative, "is").read_bytes()

    def read_oos(self, relative: str = "oos/panel.json") -> bytes:
        raise ContractError("OOS is sealed: reading it requires the controlled evaluation")

    def unlock_evaluation(self, token: str) -> dict:
        manifest = self.manifest()
        state = self._state()
        if state.get("consumed") or state.get("ticket") == "CONSUMED":
            raise ContractError("the evaluation ticket was already consumed")
        if token != self.TOKEN:
            raise ContractError("unknown evaluation identity")
        state = {"ticket": "CONSUMED", "consumed": True, "evaluated": False,
                 "manifest": manifest,
                 "code_sha256": hashlib.sha256(b"etf-evidence-synthetic").hexdigest()}
        self._write_state(state)
        return state

    def evaluate_once(self) -> dict:
        state = self._state()
        if state.get("ticket") != "CONSUMED":
            raise ContractError("evaluation requires the one-time unlock")
        if state.get("evaluated"):
            raise ContractError("the evaluation ticket was already used")
        panel = self.root / "oos" / "panel.json"
        current = self._digest(panel) if panel.is_file() else None
        bound = state.get("manifest", {}).get("oos", {}).get("sha256")
        if bound is not None and current != bound:
            raise ContractError("OOS panel changed after the ticket was issued")
        state["evaluated"] = True
        state["result"] = {"oos_sha256": current}
        self._write_state(state)
        return {"status": "EVALUATED", "physical_isolation": False,
                "oos_sha256": current,
                "note": "synthetic contract only; no OS-level isolation was established"}

    def claim_isolated(self):
        raise ContractError("physical isolation is not established; refusing to claim it")
