"""Pure strategy: reads a DataView + an immutable holdings snapshot, returns a target."""

from __future__ import annotations

from fractions import Fraction

LOT = 100


def _symbols(view, holdings):
    current = view.sessions[-1]
    return set(holdings) | set(view._signal.get(current, {}))


def rank(view, symbols):
    """Adjacent-session ratio on usable signal prices; a blocked day removes the symbol."""
    if len(view.sessions) < 2:
        return []
    previous, current = view.sessions[-2], view.sessions[-1]
    ranked = []
    for symbol in sorted(symbols):
        if view.is_full_day_blocked(symbol, previous) or view.is_full_day_blocked(symbol, current):
            continue
        start = view.signal_price(previous, symbol)
        end = view.signal_price(current, symbol)
        if not start or not end:
            continue
        ranked.append((Fraction(end, start), symbol))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [symbol for _, symbol in ranked]


def shares_for(price_milli: int, budget, lot: int = LOT) -> int:
    """Single implementation: the engine's validated sizing."""
    import core
    return core.shares_for(price_milli, budget, lot)


def decide(view, holdings, active, budget, lot: int = LOT):
    """Return (target or None, new_active).

    * no valid signal -> no new instruction, keep active but do not re-issue it
    * sizing price missing -> no instruction, state unchanged
    * rank 1 unchanged -> keep the frozen share count (no resizing on price drift)
    * holdings already equal the target -> target returned, engine reports NO_CHANGE
    """
    holdings = {k: v for k, v in holdings.items() if v}
    order = rank(view, _symbols(view, holdings))
    if not order:
        return None, active
    top = order[0]
    if active and active["symbol"] == top:
        if holdings == dict(active["target"]):
            return None, active      # already at the frozen target: no unrelated churn
        return dict(active["target"]), active   # unmet target: retry at this open
    price = view.raw_close(view.sessions[-1], top)
    if price is None:
        return None, active
    shares = shares_for(price, budget, lot)
    if shares <= 0:
        return None, active
    new_active = {"symbol": top, "target": {top: shares}}
    return dict(new_active["target"]), new_active
