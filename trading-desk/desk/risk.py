"""The hard risk layer.

Everything here is deterministic code. Research seats and models can shrink a
position or veto it; nothing they return can raise size, widen a stop, add a
trade past the daily cap, or keep the desk trading after a halt.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import floor
from pathlib import Path

from .config import RiskConfig
from .models import LONG, SHORT, Signal, Trade


@dataclass(slots=True)
class Decision:
    approved: bool
    qty: int
    reason: str
    risk_dollars: float = 0.0


class RiskManager:
    SCRATCH_R = -0.25  # losses smaller than this (in R) count as scratches

    def __init__(self, cfg: RiskConfig, kill_switch: Path | None = None, state_path: Path | None = None):
        self.cfg = cfg
        self.kill_switch = kill_switch
        self.state_path = state_path  # where day-trade dates persist across sessions
        self.day: date | None = None
        self.day_start_equity = 0.0
        self.trades_today = 0
        self.consecutive_losses = 0
        self.halt_reason: str | None = None
        self._cooldown_until: dict[str, datetime] = {}
        self._day_trade_dates: list[date] = self._load_day_trades()

    def _load_day_trades(self) -> list[date]:
        if self.state_path is None or not self.state_path.exists():
            return []
        try:
            raw = json.loads(self.state_path.read_text())
            return [date.fromisoformat(d) for d in raw.get("day_trade_dates", [])]
        except (OSError, ValueError, TypeError, AttributeError):
            return []

    def _save_day_trades(self) -> None:
        if self.state_path is None:
            return
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps({"day_trade_dates": [d.isoformat() for d in self._day_trade_dates]}))
        except OSError:
            pass

    # ---- lifecycle ---------------------------------------------------------
    def start_day(self, day: date, equity: float) -> None:
        self.day = day
        self.day_start_equity = equity
        self.trades_today = 0
        self.consecutive_losses = 0
        self.halt_reason = None
        self._cooldown_until.clear()

    @property
    def halted(self) -> bool:
        return self.halt_reason is not None

    def halt(self, reason: str) -> None:
        if self.halt_reason is None:
            self.halt_reason = reason

    def kill_switch_on(self) -> bool:
        return bool(self.kill_switch and self.kill_switch.exists())

    def check_equity(self, equity: float) -> bool:
        """Mark-to-market check. Returns True if the desk must flatten now."""
        if self.kill_switch_on():
            self.halt("kill switch file present")
            return True
        limit = self.day_start_equity * self.cfg.max_daily_loss_pct / 100.0
        if self.day_start_equity > 0 and self.day_start_equity - equity >= limit:
            self.halt(f"daily loss limit hit ({self.cfg.max_daily_loss_pct}% of start-of-day equity)")
            return True
        return False

    def on_order_submitted(self) -> None:
        self.trades_today += 1

    def on_trade_closed(self, trade: Trade) -> None:
        if trade.entry_ts.date() == trade.exit_ts.date():
            self._day_trade_dates.append(trade.exit_ts.date())
            self._save_day_trades()
        # A breakeven stop that only lost slippage is a scratch: it neither extends
        # nor resets the losing streak, and does not put the symbol in cooldown.
        if trade.r_multiple <= self.SCRATCH_R:
            self.consecutive_losses += 1
            if trade.exit_reason == "stop":
                self._cooldown_until[trade.symbol] = trade.exit_ts + timedelta(
                    minutes=self.cfg.symbol_cooldown_minutes
                )
            if self.consecutive_losses >= self.cfg.max_consecutive_losses:
                self.halt(f"{self.consecutive_losses} consecutive losses")
        elif trade.pnl > 0:
            self.consecutive_losses = 0

    def _recent_day_trades(self, today: date) -> int:
        """Day trades in the rolling window of 5 business days ending today."""
        window_start = today
        steps = 0
        while steps < 4:
            window_start -= timedelta(days=1)
            if window_start.weekday() < 5:
                steps += 1
        self._day_trade_dates = [d for d in self._day_trade_dates if d >= window_start]
        return len(self._day_trade_dates)

    # ---- the gate ----------------------------------------------------------
    def check(
        self,
        signal: Signal,
        *,
        equity: float,
        open_positions: int,
        open_symbols: set[str],
        avg_dollar_volume: float | None,
        size_multiplier: float = 1.0,
    ) -> Decision:
        cfg = self.cfg
        now = signal.ts

        def reject(reason: str) -> Decision:
            return Decision(False, 0, reason)

        if self.kill_switch_on():
            self.halt("kill switch file present")
        if self.halted:
            return reject(f"desk halted: {self.halt_reason}")
        if self.check_equity(equity):
            return reject(f"desk halted: {self.halt_reason}")
        if now.time() < cfg.first_entry:
            return reject("before first-entry time")
        if now.time() > cfg.last_entry:
            return reject("after last-entry time")
        if signal.side == SHORT and not cfg.allow_short:
            return reject("shorting disabled")
        if signal.side == LONG and not cfg.allow_long:
            return reject("long entries disabled")
        if self.trades_today >= cfg.max_trades_per_day:
            return reject("daily trade cap reached")
        if open_positions >= cfg.max_open_positions:
            return reject("max open positions reached")
        if signal.symbol in open_symbols:
            return reject("already in or entering this symbol")
        until = self._cooldown_until.get(signal.symbol)
        if until and now < until:
            return reject("symbol in cooldown after a stop-out")
        if signal.entry < cfg.min_price:
            return reject("price below minimum")
        if avg_dollar_volume is not None and avg_dollar_volume < cfg.min_avg_dollar_volume:
            return reject("average dollar volume below minimum")
        stop_ok = signal.stop < signal.entry < signal.target
        if signal.side == SHORT:
            stop_ok = signal.target < signal.entry < signal.stop
        if not stop_ok or signal.risk_per_share <= 0:
            return reject("malformed stop/target")
        if signal.reward_risk < cfg.min_reward_risk:
            return reject(f"reward:risk {signal.reward_risk:.2f} below minimum")
        # Every open position is flat by the close, so each one is a day trade in waiting.
        if (
            cfg.pdt_guard
            and equity < cfg.pdt_equity_threshold
            and self._recent_day_trades(now.date()) + open_positions >= 3
        ):
            return reject("pattern-day-trader guard: 3 day trades in 5 sessions")

        mult = min(max(float(size_multiplier), 0.0), 1.0)  # research can only shrink
        if mult <= 0:
            return reject("size multiplier is zero")
        risk_dollars = equity * cfg.risk_per_trade_pct / 100.0 * mult
        qty = floor(risk_dollars / signal.risk_per_share)
        max_notional_qty = floor(equity * cfg.max_position_pct / 100.0 / signal.entry)
        qty = min(qty, max_notional_qty)
        if qty < 1:
            return reject("position size rounds to zero")
        return Decision(True, qty, "approved", risk_dollars=qty * signal.risk_per_share)
