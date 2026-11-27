"""Stage-1 research entry: two price tracks, explicit suspension locking, two modes.

Design boundaries (see DESIGN.md):
  * signal track and execution/valuation track are separate and declared;
  * selection uses the signal track, share sizing always uses the raw execution
    close of the signal day (never the next open);
  * `can_buy` / `can_sell` are read per direction, per symbol, per session;
  * `per_symbol` locks only the restricted direction and keeps the locked
    exposure inside the portfolio budget; `atomic_skip` is the legacy
    all-or-nothing behaviour and is never selected silently.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction

SYMBOLS = ("sh.530180", "sz.159320")
CENT = Decimal("0.01")


class P0(Exception):
    """Hard failure: record evidence, non-zero exit, no performance report."""


@dataclass(frozen=True)
class Track:
    name: str
    kind: str            # "raw" | "back_adjusted"
    source: str
    snapshot_version: str
    available_at: str    # "close" only: the value is known after that session's close


@dataclass(frozen=True)
class Event:
    symbol: str
    session: str
    can_buy: bool
    can_sell: bool
    reason: str
    basis: str
    stale_ok: bool = False
    open_valid_at: str = "session_open"   # "session_open" | "later"
    missing_bar: bool = False


@dataclass
class Dataset:
    sessions: list[str]
    signal: dict[str, dict[str, int]]      # session -> symbol -> price (signal track)
    execution: dict[str, dict[str, int]]   # session -> symbol -> raw close (valuation / sizing)
    signal_track: Track
    execution_track: Track
    opens: dict[str, dict[str, int]] = field(default_factory=dict)   # raw open used for fills
    events: dict[tuple[str, str], Event] = field(default_factory=dict)
    default_state: str = "unknown"        # "assumed_open" (declared research assumption) | "unknown"
    symbols: tuple = ()                    # symbols the config declares; ranking may only use these

    def event(self, symbol: str, session: str) -> Event | None:
        return self.events.get((symbol, session))

    def _state(self, symbol: str, session: str, side: str) -> tuple[bool, str]:
        event = self.event(symbol, session)
        if event is not None:
            # Fail closed before reading the direction bits: an open that only becomes
            # valid later, or a declared missing bar, can never trade at the normal open.
            if event.open_valid_at == "later" or event.missing_bar:
                return False, event.reason
            return (event.can_buy if side == "buy" else event.can_sell), event.reason
        if self.default_state == "assumed_open":
            return True, "assumed_open (declared research assumption)"
        return False, "STATE_UNKNOWN"

    def can_buy(self, symbol: str, session: str) -> tuple[bool, str]:
        return self._state(symbol, session, "buy")

    def can_sell(self, symbol: str, session: str) -> tuple[bool, str]:
        return self._state(symbol, session, "sell")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def fee(turnover: Decimal, rate: Decimal) -> Decimal:
    return money(turnover * rate)


def rank(previous: dict[str, int], current: dict[str, int]) -> list[str]:
    ranked = []
    for symbol in sorted(set(previous) | set(current)):
        start, end = previous.get(symbol), current.get(symbol)
        if not start or not end:
            continue
        ranked.append((Fraction(end, start), symbol))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [symbol for _, symbol in ranked]


def shares_for(price_milli, budget, lot=100):
    """Exact integer sizing; rejects non-finite budgets and illegal lot sizes."""
    if isinstance(lot, bool) or not isinstance(lot, int) or lot <= 0:
        raise P0(f"lot must be a positive integer: {lot!r}")
    try:
        value = budget if isinstance(budget, Decimal) else Decimal(str(budget))
    except Exception:
        raise P0(f"budget is not a number: {budget!r}")
    if not value.is_finite():
        raise P0("budget must be finite")
    if value < 0:
        raise P0("budget must be non-negative")
    if isinstance(price_milli, bool) or not isinstance(price_milli, int) or price_milli <= 0:
        raise P0(f"price must be a strictly positive integer: {price_milli!r}")
    lots = int((value * 1000) / (lot * price_milli))
    return lot * max(0, lots)


class Book:
    def __init__(self, cash: Decimal):
        self.cash = cash
        self.lots: dict[str, list[dict]] = {}

    def quantity(self, symbol: str) -> int:
        return sum(lot["qty"] for lot in self.lots.get(symbol, []))

    def sellable(self, symbol: str, session: str) -> int:
        return sum(lot["qty"] for lot in self.lots.get(symbol, []) if lot["bought"] != session)

    def add(self, symbol: str, qty: int, session: str) -> None:
        self.lots.setdefault(symbol, []).append({"qty": qty, "bought": session})

    def remove(self, symbol: str, qty: int, session: str) -> None:
        remaining, lots = qty, self.lots.get(symbol, [])
        for lot in lots:
            if remaining == 0:
                break
            if lot["bought"] == session:
                continue
            take = min(lot["qty"], remaining)
            lot["qty"] -= take
            remaining -= take
        if remaining:
            raise P0(f"short sell of locked lot for {symbol}")
        self.lots[symbol] = [lot for lot in lots if lot["qty"] > 0]

    def snapshot(self) -> dict[str, int]:
        return {s: self.quantity(s) for s in sorted(self.lots) if self.quantity(s) > 0}


def price_at_open(dataset: Dataset, session: str, symbol: str) -> int | None:
    """Last valid close strictly BEFORE `session`; today's close is not knowable at the open."""
    index = dataset.sessions.index(session)
    for back in range(index - 1, -1, -1):
        value = dataset.execution.get(dataset.sessions[back], {}).get(symbol)
        if value is not None:
            return value
    return None


def last_valid_close(dataset: Dataset, session: str, symbol: str) -> int | None:
    index = dataset.sessions.index(session)
    for back in range(index, -1, -1):
        value = dataset.execution.get(dataset.sessions[back], {}).get(symbol)
        if value is not None:
            return value
    return None


def value_positions(book: Book, dataset: Dataset, session: str):
    """Execution-track valuation; a missing bar may fall back to a stale close if allowed."""
    total = Decimal("0.00")
    stale = []
    for symbol, qty in book.snapshot().items():
        price = dataset.execution.get(session, {}).get(symbol)
        if price is None:
            event = dataset.event(symbol, session)
            if event is None or not event.stale_ok:
                raise P0(f"no execution price for held {symbol} on {session} and no stale permission")
            price = price_at_open(dataset, session, symbol)
            if price is None:
                raise P0(f"no price ever for {symbol}")
            stale.append(symbol)
        total += Decimal(qty) * Decimal(price) / Decimal(1000)
    return total, stale


def retained_value(book: Book, dataset: Dataset, session: str, target, locked, stuck=()) -> Decimal:
    """Real decomposition of what is still held after this session's plan.

    unsellable part -> frozen (counted by locked_exposure)
    sellable part   -> retained only if it actually stays: kept by the target, or left
                       behind because the sell leg was refused
    """
    total = Decimal("0.00")
    stuck = set(stuck)
    for symbol in book.snapshot():
        held = book.quantity(symbol)
        if held <= 0:
            continue
        sell_allowed, _ = dataset.can_sell(symbol, session)
        if not sell_allowed:
            continue                       # whole position is frozen, never counted twice
        sellable = book.sellable(symbol, session)
        if sellable <= 0:
            continue
        want = (target or {}).get(symbol, 0)
        keep = sellable if symbol in stuck else max(0, min(want, sellable))
        if keep <= 0:
            continue
        price = price_at_open(dataset, session, symbol)
        if price is not None:
            total += Decimal(keep) * Decimal(price) / Decimal(1000)
    return total
def held_locks(book: Book, dataset: Dataset, session: str) -> list[dict]:
    """Positions that cannot be sold this session, independent of whether a target exists."""
    locks = []
    for symbol, qty in book.snapshot().items():
        if qty <= 0:
            continue
        allowed, reason = dataset.can_sell(symbol, session)
        if not allowed:
            locks.append({"symbol": symbol, "side": "SELL", "reason": reason})
        elif book.sellable(symbol, session) < qty:
            locks.append({"symbol": symbol, "side": "SELL", "reason": "T_PLUS_ONE"})
    return locks


def validate_targets(targets, universe, lot=100):
    """Plain ints only, inside the universe, non-negative whole lots."""
    if targets is None:
        return None
    if not isinstance(targets, dict):
        raise P0("target must be a mapping")
    clean = {}
    for symbol, qty in targets.items():
        if symbol not in universe:
            raise P0(f"target outside the trading universe: {symbol}")
        if isinstance(qty, bool) or not isinstance(qty, int):
            raise P0(f"target shares must be integers: {symbol}")
        if qty < 0 or qty % lot != 0:
            raise P0(f"target shares must be non-negative whole lots: {symbol}={qty}")
        clean[symbol] = qty
    return clean


def execute(book: Book, targets: dict[str, int] | None, session: str, dataset: Dataset,
            mode: str, fee_rate: Decimal, position_budget: Decimal | None = None) -> dict:
    """Run one session's rebalance. Returns a record; never mutates on a rejected plan."""
    base_locks = held_locks(book, dataset, session)
    universe = tuple(getattr(dataset, "symbols", ()) or
                     sorted({sym for v in dataset.execution.values() for sym in v}))
    targets = validate_targets(targets, universe)
    if targets is None:
        return {"status": "NO_TARGET", "reason": None, "trades": [], "locked": base_locks}
    opens = dataset.opens.get(session, {})
    current = book.snapshot()
    symbols = sorted(set(current) | set(targets))

    locked, legs, stuck_sells = list(base_locks), [], set()
    for symbol in symbols:
        held, want = current.get(symbol, 0), targets.get(symbol, 0)
        if held == want:
            continue
        side = "SELL" if want < held else "BUY"
        allowed, reason = (dataset.can_sell if side == "SELL" else dataset.can_buy)(symbol, session)
        if not allowed:
            if mode == "atomic_skip":
                return {"status": "SKIPPED", "reason": f"{side}_BLOCKED:{symbol}:{reason}",
                        "trades": [], "locked": locked}
            if not any(item["symbol"] == symbol for item in locked):
                locked.append({"symbol": symbol, "side": side, "reason": reason, "blocking": True})
            stuck_sells.add(symbol)
            continue
        price = opens.get(symbol)
        if price is None:
            if mode == "atomic_skip":
                return {"status": "SKIPPED", "reason": f"MISSING_PRICE:{symbol}", "trades": [], "locked": locked}
            if side == "SELL":
                stuck_sells.add(symbol)
            if not any(item["symbol"] == symbol for item in locked):
                locked.append({"symbol": symbol, "side": side, "reason": "MISSING_PRICE", "blocking": True})
            continue
        qty = abs(want - held)
        if side == "SELL" and book.sellable(symbol, session) < qty:
            if mode == "atomic_skip":
                return {"status": "SKIPPED", "reason": f"UNSELLABLE:{symbol}", "trades": [], "locked": locked}
            if not any(item["symbol"] == symbol for item in locked):
                locked.append({"symbol": symbol, "side": side, "reason": "T_PLUS_ONE", "blocking": True})
            stuck_sells.add(symbol)
            continue
        turnover = Decimal(qty) * Decimal(price) / Decimal(1000)
        legs.append({"side": side, "symbol": symbol, "qty": qty, "price_milli": price,
                     "turnover": turnover, "fee": fee(turnover, fee_rate)})

    if mode == "atomic_skip" and any(item.get("blocking") for item in locked):
        return {"status": "SKIPPED", "reason": "LOCKED_SYMBOL", "trades": [], "locked": locked}

    sells = [leg for leg in legs if leg["side"] == "SELL"]
    buys = [leg for leg in legs if leg["side"] == "BUY"]

    if mode == "atomic_skip":
        inflow = sum((l["turnover"] - l["fee"] for l in sells), Decimal("0.00"))
        outflow = sum((l["turnover"] + l["fee"] for l in buys), Decimal("0.00"))
        if book.cash + inflow < outflow:
            return {"status": "SKIPPED", "reason": "INSUFFICIENT_CASH", "trades": [], "locked": locked}
        for leg in sells + buys:
            _apply(book, leg, session)
        return {"status": "EXECUTED", "reason": None, "trades": sells + buys, "locked": locked}

    # per_symbol: settle the sells, then spend what is really available, by code order.
    for leg in sells:
        _apply(book, leg, session)
    executed = list(sells)
    rejected = []
    frozen_value = locked_exposure(book, dataset, session, locked) if locked else Decimal("0.00")
    retained = retained_value(book, dataset, session, targets, locked, stuck_sells)
    cap = None if position_budget is None else max(Decimal("0.00"), position_budget - frozen_value - retained)
    spent = Decimal("0.00")
    for leg in buys:
        cost = leg["turnover"] + leg["fee"]
        if book.cash < cost:
            rejected.append({"symbol": leg["symbol"], "reason": "INSUFFICIENT_CASH"})
            continue
        if cap is not None and spent + leg["turnover"] > cap:
            rejected.append({"symbol": leg["symbol"], "reason": "BUDGET_EXCEEDED"})
            continue
        _apply(book, leg, session)
        executed.append(leg)
        spent += leg["turnover"]
    status = "EXECUTED" if executed else "NO_CHANGE"
    return {"status": status, "reason": None, "trades": executed, "locked": locked,
            "rejected_buys": rejected}


def _apply(book: Book, leg: dict, session: str) -> None:
    if leg["side"] == "SELL":
        book.cash += leg["turnover"] - leg["fee"]
        book.remove(leg["symbol"], leg["qty"], session)
    else:
        book.cash -= leg["turnover"] + leg["fee"]
        book.add(leg["symbol"], leg["qty"], session)


def locked_exposure(book: Book, dataset: Dataset, session: str, locked: list[dict]) -> Decimal:
    """Frozen value of the really unsellable part only (partial T+1 included)."""
    total = Decimal("0.00")
    seen = set()
    for item in locked:
        symbol = item["symbol"]
        if symbol in seen:
            continue
        seen.add(symbol)
        held = book.quantity(symbol)
        if held <= 0:
            continue
        sell_allowed, _reason = dataset.can_sell(symbol, session)
        unsellable = held if not sell_allowed else held - book.sellable(symbol, session)
        if unsellable <= 0:
            continue
        price = price_at_open(dataset, session, symbol)
        if price is None:
            raise P0(f"locked {symbol} has no valuation basis")
        total += Decimal(unsellable) * Decimal(price) / Decimal(1000)
    return total
