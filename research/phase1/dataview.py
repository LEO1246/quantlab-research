"""Read-only, time-truncated view for the strategy (P0 item 1)."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from core import Event


class LookaheadError(Exception):
    """Asked for data that did not exist at that decision time."""


def _freeze(mapping):
    return MappingProxyType({
        key: MappingProxyType(dict(value)) if isinstance(value, Mapping) else value
        for key, value in mapping.items()
    })


class DataView:
    """Immutable prefix of the data. The strategy never receives the Dataset."""

    __slots__ = ("_sessions", "_signal", "_raw", "_events", "_cursor")

    def __init__(self, sessions, signal, raw_close, events, cursor):
        object.__setattr__(self, "_sessions", tuple(sessions))
        object.__setattr__(self, "_signal", _freeze(signal))
        object.__setattr__(self, "_raw", _freeze(raw_close))
        object.__setattr__(self, "_events", _freeze(events))
        object.__setattr__(self, "_cursor", cursor)

    def __setattr__(self, name, value):
        raise AttributeError("DataView is immutable")

    @property
    def sessions(self):
        return self._sessions

    @property
    def cursor(self):
        return self._cursor

    def _check(self, session):
        if session not in self._sessions:
            raise LookaheadError(f"session {session} is beyond the decision point")

    def signal_price(self, session, symbol):
        self._check(session)
        return self._signal.get(session, {}).get(symbol)

    def raw_close(self, session, symbol):
        self._check(session)
        return self._raw.get(session, {}).get(symbol)

    def state(self, symbol, session):
        self._check(session)
        event = self._events.get((symbol, session))
        if event is None:
            return True, True, "assumed_open"
        return event.can_buy, event.can_sell, event.reason

    def is_full_day_blocked(self, symbol, session):
        """Hidden from the return series when the whole session is unusable."""
        self._check(session)
        event = self._events.get((symbol, session))
        if event is None:
            return False
        if event.missing_bar:
            return True
        return (not event.can_buy and not event.can_sell
                and event.open_valid_at == "session_open")


def build_view(dataset, index):
    session = dataset.sessions[index]
    prefix = dataset.sessions[: index + 1]
    signal = {s: dataset.signal.get(s, {}) for s in prefix}
    raw = {s: dataset.execution.get(s, {}) for s in prefix}
    events = {(k[0], k[1]): v for k, v in dataset.events.items() if k[1] in prefix}
    return DataView(prefix, signal, raw, events, session)
