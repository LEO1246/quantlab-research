"""Point-in-time corporate-action evidence and the two price tracks.

Only synthetic inputs here. Every event carries its disclosure / availability /
effective times and a version, so a signal can be rebuilt from what was knowable at
the decision instant - never from a supplier's latest revised table.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation


class EvidenceError(Exception):
    """Fail-closed evidence problem; the caller must not trade on it."""


def _time(value):
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise EvidenceError(f"bad timestamp: {value!r}: {exc}")


@dataclass(frozen=True)
class CorporateAction:
    event_id: str
    symbol: str
    kind: str                      # "cash_dividend" | "split"
    announced_at: str              # 公告时间
    available_at: str              # 决策方可获得的时间
    effective_at: str              # 生效/除权除息日
    record_date: str | None
    pay_date: str | None
    version: int = 1
    supersedes: str | None = None
    cash_per_share: str | None = None
    adjust_factor: str | None = None          # evidence-backed rebase multiplier
    ratio_num: int | None = None
    ratio_den: int | None = None
    currency: str | None = None
    rounding: str | None = None
    source: str | None = None
    evidence_id: str | None = None

    def validate(self):
        for name in ("event_id", "symbol", "kind", "announced_at", "available_at",
                     "effective_at", "source", "evidence_id"):
            if not getattr(self, name):
                raise EvidenceError(f"corporate action missing {name}")
        if self.kind not in ("cash_dividend", "split"):
            raise EvidenceError(f"unsupported action kind: {self.kind}")
        for name in ("announced_at", "available_at", "effective_at"):
            _time(getattr(self, name))
        if self.kind == "cash_dividend":
            if self.cash_per_share is None or self.currency is None:
                raise EvidenceError("cash dividend needs cash_per_share and currency")
            try:
                Decimal(self.cash_per_share)
            except (InvalidOperation, ValueError):
                raise EvidenceError("cash_per_share must be decimal")
            if self.record_date is None or self.pay_date is None:
                raise EvidenceError("cash dividend needs record_date and pay_date")
        if self.kind == "split":
            if not (isinstance(self.ratio_num, int) and isinstance(self.ratio_den, int)
                    and self.ratio_num > 0 and self.ratio_den > 0):
                raise EvidenceError("split needs positive integer ratio")
            if self.ratio_num == self.ratio_den:
                raise EvidenceError("split ratio cannot be 1:1")
        if self.rounding and self.rounding not in ("floor", "ceil", "round_half_up", "exact"):
            raise EvidenceError(f"unsupported rounding rule: {self.rounding}")
        return self


@dataclass
class EvidenceBook:
    """All announced versions, plus the corrections that supersede them."""

    actions: list[CorporateAction] = field(default_factory=list)

    def add(self, action: CorporateAction):
        action.validate()
        if any(existing.event_id == action.event_id for existing in self.actions):
            raise EvidenceError(f"duplicate event id: {action.event_id}")
        self.actions.append(action)
        return self

    def known_at(self, instant: str):
        """Versions whose availability time has passed, newest correction wins."""
        moment = _time(instant)
        visible = [a for a in self.actions
                   if _time(a.available_at) <= moment
                   and _time(a.announced_at) <= moment]
        superseded = {a.supersedes for a in visible if a.supersedes}
        return [a for a in visible
                if a.event_id not in superseded
                and (a.supersedes is None or a.supersedes in {x.event_id for x in self.actions})]


def _decision_date(instant: str) -> str:
    return _time(instant).date().isoformat()


def adjusted_series(evidence: EvidenceBook, symbol: str, closes: dict, instant: str,
                    as_of_session: str | None = None):
    """True back-adjustment for one decision instant (old base is preserved).

    * the cut-off date comes from the timezone-aware decision instant; an
      ``as_of_session`` hint may only narrow it, never extend into the future;
    * only sessions at or before the cut-off are returned;
    * only actions available at ``instant`` and already effective by the cut-off
      adjust prices;
    * a split rebases the sessions on/after its effective date onto the old base
      (new price x ratio_num/ratio_den), so the earlier anchor is untouched;
    * a cash dividend needs an evidence-backed ``adjust_factor`` (post/pre ratio);
      later sessions are divided by it to restore the cum-dividend base.
    """
    moment = _time(instant)
    decision = moment.date().isoformat()
    if as_of_session is not None:
        decision = min(decision, as_of_session)     # a hint may only narrow the window
    applicable = []
    for action in evidence.known_at(instant):
        if action.symbol != symbol or action.effective_at > decision:
            continue
        if action.kind == "cash_dividend" and not action.adjust_factor:
            raise EvidenceError(
                f"cash dividend {action.event_id} has no evidence-backed adjust_factor")
        applicable.append(action)
    out = {}
    for session in sorted(closes):
        if session > decision:
            continue
        value = Decimal(str(closes[session]))
        for action in applicable:
            if session >= action.effective_at:
                if action.kind == "split":
                    value *= Decimal(action.ratio_num) / Decimal(action.ratio_den)
                else:
                    value /= Decimal(action.adjust_factor)
        out[session] = value
    return out


def signal_decision(day: str, time_of_day: str, utc_offset: str) -> dict:
    """The exact per-session decision rule handed to the Phase 1 validator."""
    if not (isinstance(time_of_day, str) and len(time_of_day.split(":")) in (2, 3)):
        raise EvidenceError(f"bad decision time: {time_of_day!r}")
    if not (isinstance(utc_offset, str) and utc_offset[:1] in "+-"
            and len(utc_offset) == 6 and utc_offset[3] == ":"):
        raise EvidenceError(f"bad utc offset: {utc_offset!r}")
    return {"time_of_day": time_of_day, "utc_offset": utc_offset, "sessions": [day]}


def phase1_signal_decision(day: str, time_of_day: str, utc_offset: str) -> dict:
    """Shape accepted by the audited Phase 1 loader (no global cutoff allowed)."""
    return {"time_of_day": time_of_day, "utc_offset": utc_offset}
