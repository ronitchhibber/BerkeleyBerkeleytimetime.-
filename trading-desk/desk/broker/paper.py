"""Simulated bracket-order broker driven by bars.

Fill model (deliberately conservative):
  * market entries fill at the NEXT bar's open, plus adverse slippage;
  * a stop that the bar gaps through fills at the open, otherwise at the stop,
    both with adverse slippage;
  * targets are limit fills at the target (or the open if it gaps beyond);
  * if a bar touches both stop and target, the stop is assumed to fill first.
"""

from __future__ import annotations

from datetime import datetime

from ..config import BrokerConfig
from ..models import LONG, Bar, Order, Position, Trade


class PaperBroker:
    live = False

    def __init__(self, cfg: BrokerConfig, tf_minutes: int = 5):
        self.cfg = cfg
        self.tf_minutes = tf_minutes
        self.cash = cfg.starting_cash  # starting cash + realized P&L
        self.positions: dict[str, Position] = {}
        self.pending: dict[str, Order] = {}
        self.last_price: dict[str, float] = {}

    # ---- account -----------------------------------------------------------
    def equity(self) -> float:
        unrealized = sum(p.unrealized(self.last_price.get(s, p.entry_price)) for s, p in self.positions.items())
        return self.cash + unrealized

    def open_symbols(self) -> set[str]:
        return set(self.positions) | set(self.pending)

    def position_count(self) -> int:
        return len(self.positions) + len(self.pending)

    # ---- order flow --------------------------------------------------------
    def submit(self, order: Order) -> None:
        if order.symbol in self.positions or order.symbol in self.pending:
            raise ValueError(f"already have exposure or a working order in {order.symbol}")
        if order.qty < 1:
            raise ValueError("order quantity must be >= 1")
        self.pending[order.symbol] = order

    def cancel_pending(self) -> int:
        n = len(self.pending)
        self.pending.clear()
        return n

    def poll(self, ts: datetime) -> list[Trade]:  # venue sync hook; nothing to do in simulation
        return []

    def _slip(self, price: float, adverse_up: bool) -> float:
        delta = price * self.cfg.slippage_bps / 10_000.0
        return price + delta if adverse_up else price - delta

    def _close(self, pos: Position, price: float, ts: datetime, reason: str) -> Trade:
        exit_fee = self.cfg.commission_per_share * pos.qty
        fees = pos.fees + exit_fee
        pnl = (price - pos.entry_price) * pos.qty * pos.direction - fees
        self.cash += (price - pos.entry_price) * pos.qty * pos.direction - exit_fee
        risk = pos.initial_risk_per_share * pos.qty
        del self.positions[pos.symbol]
        return Trade(
            symbol=pos.symbol,
            side=pos.side,
            qty=pos.qty,
            setup=pos.setup,
            entry_ts=pos.entry_ts,
            entry_price=pos.entry_price,
            exit_ts=ts,
            exit_price=price,
            exit_reason=reason,
            pnl=pnl,
            r_multiple=pnl / risk if risk > 0 else 0.0,
            fees=fees,
        )

    def on_bar(self, bar: Bar) -> list[Trade]:
        """Advance one symbol by one bar: fill a pending entry, then test exits."""
        closed: list[Trade] = []
        symbol = bar.symbol
        just_entered = False
        order = self.pending.pop(symbol, None)
        if order is not None:
            is_long = order.side == LONG
            fill = self._slip(bar.open, adverse_up=is_long)
            # Skip the entry if the open already sits beyond the stop or target.
            beyond = (fill <= order.stop or fill >= order.target) if is_long else (fill >= order.stop or fill <= order.target)
            if not beyond:
                fee = self.cfg.commission_per_share * order.qty
                self.cash -= fee
                self.positions[symbol] = Position(
                    symbol=symbol,
                    side=order.side,
                    qty=order.qty,
                    entry_price=fill,
                    entry_ts=bar.ts,
                    stop=order.stop,
                    target=order.target,
                    initial_stop=order.stop,
                    setup=order.setup,
                    order_id=order.id,
                    fees=fee,
                )
                just_entered = True

        pos = self.positions.get(symbol)
        if pos is not None:
            end = bar.end(self.tf_minutes)
            is_long = pos.side == LONG
            trade: Trade | None = None
            if is_long:
                if not just_entered and bar.open <= pos.stop:
                    trade = self._close(pos, self._slip(bar.open, adverse_up=False), bar.ts, "stop")
                elif bar.low <= pos.stop:
                    trade = self._close(pos, self._slip(pos.stop, adverse_up=False), end, "stop")
                elif not just_entered and bar.open >= pos.target:
                    trade = self._close(pos, bar.open, bar.ts, "target")
                elif bar.high >= pos.target:
                    trade = self._close(pos, pos.target, end, "target")
            else:
                if not just_entered and bar.open >= pos.stop:
                    trade = self._close(pos, self._slip(bar.open, adverse_up=True), bar.ts, "stop")
                elif bar.high >= pos.stop:
                    trade = self._close(pos, self._slip(pos.stop, adverse_up=True), end, "stop")
                elif not just_entered and bar.open <= pos.target:
                    trade = self._close(pos, bar.open, bar.ts, "target")
                elif bar.low <= pos.target:
                    trade = self._close(pos, pos.target, end, "target")
            if trade is not None:
                closed.append(trade)
            elif self.cfg.breakeven_at_r > 0 and not pos.moved_to_breakeven:
                trigger = self.cfg.breakeven_at_r * pos.initial_risk_per_share
                favorable = (bar.high - pos.entry_price) if is_long else (pos.entry_price - bar.low)
                if favorable >= trigger:
                    pos.stop = pos.entry_price
                    pos.moved_to_breakeven = True
        self.last_price[symbol] = bar.close
        return closed

    def flatten_all(self, ts: datetime, reason: str, prices: dict[str, float] | None = None) -> list[Trade]:
        """Cancel working entries and close every position at market."""
        self.cancel_pending()
        closed = []
        for symbol in list(self.positions):
            pos = self.positions[symbol]
            mark = (prices or {}).get(symbol, self.last_price.get(symbol, pos.entry_price))
            closed.append(self._close(pos, self._slip(mark, adverse_up=pos.side != LONG), ts, reason))
        return closed
