"""Independent cash/share ledger plus a small audited execution step.

Cash dividends freeze an entitlement at the record close, become a receivable on the
ex date (not spendable, not double counted) and only move to cash on the pay date.
Splits change share counts, sell eligibility, the opening budget basis, and cancel
pending share targets explicitly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP

from evidence import CorporateAction, EvidenceError

CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass
class Ledger:
    cash: Decimal = Decimal("0.00")
    positions: dict = field(default_factory=dict)
    locked: dict = field(default_factory=dict)
    receivable: Decimal = Decimal("0.00")
    applied: set = field(default_factory=set)

    def market_value(self, prices: dict) -> Decimal:
        total = Decimal("0.00")
        for symbol, qty in self.positions.items():
            if symbol not in prices:
                raise EvidenceError(f"no price for held {symbol}")
            total += qty * Decimal(str(prices[symbol]))
        return money(total)

    def nav(self, prices: dict) -> Decimal:
        return money(self.cash + self.market_value(prices) + self.receivable)

    def buy(self, symbol: str, qty: Decimal, price: Decimal):
        cost = money(qty * Decimal(str(price)))
        if cost > self.cash:
            raise EvidenceError("insufficient available cash")
        self.cash = money(self.cash - cost)
        self.positions[symbol] = self.positions.get(symbol, Decimal(0)) + qty

    def sell(self, symbol: str, qty: Decimal, price: Decimal):
        held = self.positions.get(symbol, Decimal(0))
        if qty > held:
            raise EvidenceError("cannot sell more than held")
        self.cash = money(self.cash + money(qty * Decimal(str(price))))
        left = held - qty
        if left == 0:
            self.positions.pop(symbol)
        else:
            self.positions[symbol] = left

    def freeze_entitlement(self, action: CorporateAction, qty: Decimal | None = None):
        if action.kind != "cash_dividend":
            raise EvidenceError("only cash dividends create an entitlement")
        key = action.event_id + ":freeze"
        if key in self.applied:
            raise EvidenceError(f"event already applied: {action.event_id}")
        qty = self.positions.get(action.symbol, Decimal(0)) if qty is None else qty
        self.locked[action.event_id] = {"qty": qty,
                                        "amount": money(qty * Decimal(action.cash_per_share))}
        self.applied.add(key)

    def mark_ex_date(self, action: CorporateAction):
        if action.event_id not in self.locked:
            raise EvidenceError(f"no entitlement locked for {action.event_id}")
        key = action.event_id + ":receivable"
        if key in self.applied:
            return
        self.receivable = money(self.receivable + self.locked[action.event_id]["amount"])
        self.applied.add(key)

    def pay(self, action: CorporateAction):
        if action.event_id + ":paid" in self.applied:
            return
        if action.event_id + ":receivable" not in self.applied:
            raise EvidenceError("cannot pay before the ex-date receivable exists")
        amount = self.locked[action.event_id]["amount"]
        self.cash = money(self.cash + amount)
        self.receivable = money(self.receivable - amount)
        self.applied.add(action.event_id + ":paid")

    def apply_split(self, action: CorporateAction, pending_targets: dict | None = None):
        """Convert ONLY the target security, with the announced share rule.

        * ratio is an exact integer fraction (or exact decimal scaled to integers);
        * ``exact`` refuses any remainder, ``floor``/``ceil``/``round_half_up`` apply
          the announced rule;
        * validation happens before any mutation: a refusal leaves positions, cash,
          locked entitlements and pending targets untouched;
        * odd lots are kept and flagged, never silently rounded away;
        * pending share targets for that security are cancelled explicitly; other
          securities' targets are untouched.
        """
        if action.kind != "split":
            raise EvidenceError("not a split")
        if action.event_id + ":split" in self.applied:
            raise EvidenceError(f"split already applied: {action.event_id}")
        if not action.rounding:
            raise EvidenceError("fractional shares unsupported without an evidence-backed rule")
        symbol = action.symbol
        if symbol not in self.positions:
            raise EvidenceError(f"no position in {symbol}")
        held = self.positions[symbol]
        raw = held * Decimal(action.ratio_num) / Decimal(action.ratio_den)
        if action.rounding == "exact":
            if raw != raw.to_integral_value():
                raise EvidenceError(
                    f"exact rule leaves a remainder for {symbol}: {raw}")
            converted = raw
        elif action.rounding == "floor":
            converted = raw.to_integral_value(rounding=ROUND_FLOOR)
        elif action.rounding == "ceil":
            converted = raw.to_integral_value(rounding=ROUND_CEILING)
        else:
            converted = raw.to_integral_value(rounding=ROUND_HALF_UP)
        if converted <= 0:
            raise EvidenceError(f"split would remove the whole position: {symbol}")
        cancelled = {}
        for pending_symbol, target in (pending_targets or {}).items():
            if pending_symbol == symbol:
                cancelled[symbol] = {"old_target": target, "reason": "SPLIT_REBASED"}
        # validated: only now mutate
        self.positions[symbol] = converted
        self.applied.add(action.event_id + ":split")
        odd_lot = converted % 100 != 0
        return {"converted": {symbol: (held, converted)},
                "cancelled_targets": cancelled,
                "odd_lot": {symbol: odd_lot},
                "cash_unchanged": self.cash}

    def post_ex_date_cash(self, action: CorporateAction, qty: Decimal | None = None):
        """Book a cash distribution at the ex-date close when record/pay dates are absent.

        The explicit record/pay path (freeze -> receivable -> pay) stays available and
        unchanged; this is the fallback for evidence that only carries the ex-date.
        """
        if action.kind != "cash_dividend":
            raise EvidenceError("only cash dividends post cash")
        key = action.event_id + ":direct"
        if key in self.applied:
            return
        if action.event_id in self.locked:
            if action.event_id + ":receivable" not in self.applied:
                self.mark_ex_date(action)
            self.pay(action)
            self.applied.add(key)
            return
        shares = self.positions.get(action.symbol, Decimal(0)) if qty is None else qty
        if shares <= 0:
            raise EvidenceError(f"no holding in {action.symbol} to receive the distribution")
        amount = money(shares * Decimal(action.cash_per_share))
        self.cash = money(self.cash + amount)
        self.applied.add(key)

    def opening_budget(self, prices: dict) -> dict:
        shares = {symbol: qty for symbol, qty in self.positions.items()}
        value = sum((qty * Decimal(str(prices[s])) for s, qty in shares.items()), Decimal("0.00"))
        return {"shares": shares, "notional": money(value)}

    def execute(self, targets: dict, statuses: dict, prices: dict,
                portfolio_budget: Decimal, fee_rate: Decimal = Decimal("0")):
        """One opening execution: sells first, then buys in code order.

        * every held position that cannot be sold is frozen at its pre-open value,
          whether or not it appears in the target;
        * positions that stay held also consume the nominal budget;
        * the nominal budget compares turnover only; commission is charged to cash.
        """
        if fee_rate is None or Decimal(str(fee_rate)) < 0:
            raise EvidenceError("fee_rate must be a non-negative decimal")
        fee_rate = Decimal(str(fee_rate))
        trades, rejected = [], []
        current = dict(self.positions)

        for symbol in sorted(set(current) | set(targets)):
            want = targets.get(symbol, Decimal(0))
            held = current.get(symbol, Decimal(0))
            if want == held:
                continue
            status = statuses.get(symbol)
            if status is None:
                rejected.append({"symbol": symbol, "reason": "STATUS_UNKNOWN"})
                continue
            price = Decimal(str(prices.get(symbol)))
            if want < held:
                qty = held - want
                if not status.can_sell:
                    rejected.append({"symbol": symbol,
                                     "reason": f"SELL_BLOCKED:{status.state}"})
                    continue
                turnover = money(qty * price)
                fee = money(turnover * fee_rate)
                self.cash = money(self.cash + turnover - fee)
                left = held - qty
                if left == 0:
                    self.positions.pop(symbol, None)
                else:
                    self.positions[symbol] = left
                trades.append({"side": "SELL", "symbol": symbol, "qty": qty,
                               "price": str(price), "fee": str(fee)})

        frozen = Decimal("0.00")
        retained = Decimal("0.00")
        for symbol, qty in self.positions.items():
            status = statuses.get(symbol)
            blocked = status is None or not status.can_sell
            value = qty * Decimal(str(prices.get(symbol)))
            if blocked:
                frozen += value
            elif symbol in targets and targets[symbol] >= qty:
                retained += value
        cap = max(Decimal("0.00"), portfolio_budget - frozen - retained)
        spent = Decimal("0.00")

        for symbol in sorted(targets):
            want = targets[symbol]
            held = self.positions.get(symbol, Decimal(0))
            if want <= held:
                continue
            status = statuses.get(symbol)
            if status is None or not status.can_buy:
                rejected.append({"symbol": symbol,
                                 "reason": f"BUY_BLOCKED:{status.state if status else 'UNKNOWN'}"})
                continue
            qty = want - held
            price = Decimal(str(prices.get(symbol)))
            turnover = money(qty * price)
            fee = money(turnover * fee_rate)
            if spent + turnover > cap:
                rejected.append({"symbol": symbol, "reason": "BUDGET_EXCEEDED"})
                continue
            if turnover + fee > self.cash:
                rejected.append({"symbol": symbol, "reason": "INSUFFICIENT_CASH"})
                continue
            self.cash = money(self.cash - turnover - fee)
            self.positions[symbol] = held + qty
            spent += turnover
            trades.append({"side": "BUY", "symbol": symbol, "qty": qty,
                           "price": str(price), "fee": str(fee)})

        return {"trades": trades, "rejected": rejected}
