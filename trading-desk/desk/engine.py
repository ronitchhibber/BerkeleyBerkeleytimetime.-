"""The trading engine: one code path for backtest, shadow, paper and live.

Per bar group (all symbols' bars for one timestamp):
  1. broker advances (fills entries at the bar open, tests stops/targets)
  2. indicators update
  3. on the session's first group, the research desk writes the brief
  4. equity check: daily loss limit / kill switch -> halt and flatten
  5. at flatten time: close everything, no positions are carried overnight
  6. strategies propose -> brief filter -> hard risk check -> ticket gate -> order
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import Callable, Iterable

from .brief import Brief
from .config import Config
from .indicators import SymbolState
from .journal import Journal, compute_stats
from .models import Bar, Order, Signal, Trade
from .research import ResearchDesk
from .risk import RiskManager
from .strategies import build_strategies

NewsFn = Callable[[str, float | None], list[dict]]


@dataclass(slots=True)
class DaySummary:
    day: str
    equity: float
    trades: int
    pnl: float
    halted: str | None
    brief_source: str


class Engine:
    def __init__(
        self,
        cfg: Config,
        broker,
        *,
        desk: ResearchDesk | None = None,
        journal: Journal | None = None,
        risk: RiskManager | None = None,
        news_fn: NewsFn | None = None,
        brief_override: Brief | None = None,
        log: Callable[[str], None] | None = None,
    ):
        self.cfg = cfg
        self.broker = broker
        self.desk = desk
        self.journal = journal or Journal()
        self.risk = risk or RiskManager(cfg.risk)
        self.news_fn = news_fn
        self.brief_override = brief_override
        self.log = log or (lambda _msg: None)
        self.tf = cfg.strategy.timeframe_minutes
        self.strategies = build_strategies(cfg.strategy)
        self.states: dict[str, SymbolState] = {}
        for strategy in self.strategies:
            strategy.states = self.states  # cross-symbol context (benchmark trend, ranking)
        self.day: date | None = None
        self.brief: Brief | None = None
        self.days: list[DaySummary] = []
        self._order_seq = 0
        # Live loops set these so a signal cannot be sent long after it fired
        # (for example when a model call at the ticket gate was slow).
        self.now_fn: Callable[[], datetime] | None = None
        self.max_signal_age_seconds: float | None = None
        self._live = bool(getattr(broker, "live", False))
        self._halt_flattened = False
        self._flattened_today = False
        self._day_trades_start = 0
        self._starting_equity = broker.equity()

    def _state(self, symbol: str) -> SymbolState:
        st = self.states.get(symbol)
        if st is None:
            st = self.states[symbol] = SymbolState(symbol, self.tf, self.cfg.strategy.orb_minutes)
        return st

    # ---- warm-up (history only, no trading) --------------------------------
    def warm(self, bars: Iterable[Bar]) -> None:
        """Feed prior sessions so daily stats and volume profiles exist on day one."""
        for bar in bars:
            st = self._state(bar.symbol)
            if st.day != bar.ts.date():
                st.start_day(bar.ts.date())
            st.update(bar)
        for st in self.states.values():
            st.end_day()

    # ---- session lifecycle -------------------------------------------------
    def _start_day(self, day: date) -> None:
        self.day = day
        self.brief = None
        self._flattened_today = False
        self._halt_flattened = False
        self._day_trades_start = len(self.journal.trades)
        for st in self.states.values():
            st.start_day(day)
        baseline = getattr(self.broker, "day_start_equity", self.broker.equity)()
        self.risk.start_day(day, baseline)
        if self._live:
            # Learn what the account already holds (a restart, a manual trade).
            for trade in self.broker.poll(datetime.combine(day, datetime.min.time())):
                self._record_close(trade)
            untracked = sorted(getattr(self.broker, "untracked", ()))
            if untracked:
                self.log(
                    f"WARNING: account already holds {', '.join(untracked)}, not opened by this session. "
                    "They count toward position limits and will be closed at flatten time."
                )

    def finish(self) -> None:
        """Close out the current session (call after the last bar)."""
        if self.day is None:
            return
        day = self.day.isoformat()
        last_ts = max((st.bars[-1].end(self.tf) for st in self.states.values() if st.bars), default=None)
        if last_ts is not None and self.broker.position_count():
            try:
                self._flatten(last_ts, "flatten")
            except Exception as exc:
                self.log(f"FLATTEN FAILED at session end: {exc!r}. CHECK THE ACCOUNT FOR OPEN POSITIONS.")
        for st in self.states.values():
            st.end_day()
        equity = self.broker.equity()
        self.journal.end_of_day(day, equity)
        trades, decisions = self.journal.day_slice(day)
        summary = DaySummary(
            day=day,
            equity=equity,
            trades=len(trades),
            pnl=sum(t.pnl for t in trades),
            halted=self.risk.halt_reason,
            brief_source=self.brief.source if self.brief else "none",
        )
        self.days.append(summary)
        if self.desk is not None and self.desk.workspace is not None and trades:
            day_stats = compute_stats(trades, [(day, equity)], self.risk.day_start_equity)
            self.desk.close_review(day, [t.to_dict() for t in trades], decisions, day_stats, self.brief)
        self.log(
            f"{day} close: equity {equity:,.2f}, {summary.trades} trades, P&L {summary.pnl:+,.2f}"
            + (f", halted: {summary.halted}" if summary.halted else "")
        )
        self.day = None

    # ---- brief -------------------------------------------------------------
    def universe_context(self, indicative: dict[str, float] | None = None) -> list[dict]:
        """Per-symbol rows for the research desk, limited to warmed-up symbols.

        Before the open there are no bars yet; pass `indicative` (latest pre-market
        prices) and the gap is measured from those instead of the first bar.
        """
        rows = []
        for symbol in sorted(self.states):
            st = self.states[symbol]
            if len(st.daily) < self.cfg.strategy.warmup_days:
                continue
            snap = st.snapshot()
            if st.bars:
                last, open_, gap = snap["last"], round(st.bars[0].open, 4), snap["gap_pct"]
            elif indicative and indicative.get(symbol) and st.prev_close:
                last = open_ = round(float(indicative[symbol]), 4)
                gap = round((last / st.prev_close - 1.0) * 100.0, 2)
            else:
                continue
            row = {
                "symbol": symbol,
                "last": last,
                "open": open_,
                "prev_close": snap["prev_close"],
                "gap_pct": gap,
                "rvol": snap["rvol"],
                "atr_daily_pct": snap["atr_daily_pct"],
                "avg_dollar_volume": snap["avg_dollar_volume"],
                "trend_5d_pct": snap["trend_5d_pct"],
            }
            row["news"] = self.news_fn(symbol, gap) if self.news_fn else []
            rows.append(row)
        return rows

    def premarket_brief(self, day: date, indicative: dict[str, float]) -> Brief:
        """Build a brief before the open from daily history plus indicative prices."""
        universe = self.universe_context(indicative)
        day_s = day.isoformat()
        if not universe:
            return Brief.stand_down(day_s, "no symbols have enough history or a pre-market price")
        if self.desk is None:
            return Brief.rules_only(day_s, [u["symbol"] for u in universe])
        return self.desk.morning(day_s, universe)

    def _build_brief(self) -> Brief:
        day = self.day.isoformat()
        if self.brief_override is not None:
            brief = self.brief_override
        else:
            universe = self.universe_context()
            if not universe:
                brief = Brief.stand_down(day, "no symbols have enough history yet (warm-up)")
            elif self.desk is None:
                brief = Brief.rules_only(day, [u["symbol"] for u in universe])
            else:
                brief = self.desk.morning(day, universe)
        tradable = [c.symbol for c in brief.tickers.values() if c.bias != "avoid"]
        self.log(
            f"{day} brief [{brief.source}]: "
            + ("NO-TRADE DAY" if brief.no_trade_day else f"{len(tradable)} tradable: {', '.join(sorted(tradable))}")
        )
        return brief

    # ---- main step ---------------------------------------------------------
    def process(self, bars: list[Bar], *, tradable: bool = True) -> None:
        """Handle every symbol's bar for one timestamp.

        `tradable=False` is for bars that arrived too late to act on (a live
        session started mid-day, or a feed catching up after an outage): state,
        exits, halts and the flatten still run, but no new order is sent.
        """
        if not bars:
            return
        ts = bars[0].ts
        if self.day != ts.date():
            if self.day is not None:
                self.finish()
            self._start_day(ts.date())
        close_ts = ts + timedelta(minutes=self.tf)

        for bar in bars:
            for trade in self.broker.on_bar(bar):
                self._record_close(trade)
            st = self._state(bar.symbol)
            if st.day != self.day:
                st.start_day(self.day)
            st.update(bar)
        for trade in self.broker.poll(close_ts):
            self._record_close(trade)

        if self.brief is None:
            self.brief = self._build_brief()

        self._enforce_halt(close_ts)
        if close_ts.time() >= self.cfg.risk.flatten_at:
            if not self._flattened_today:
                self._flatten(close_ts, "flatten")
                self._flattened_today = True
            return
        if self.risk.halted:
            return

        for bar in bars:
            st = self.states[bar.symbol]
            for strategy in self.strategies:
                for signal in strategy.on_bar(st, bar):
                    if tradable:
                        self._handle(signal, st)
                    else:
                        self._decide(signal, "stale", False, "bar arrived too late to act on")

    def _enforce_halt(self, ts: datetime) -> None:
        """Daily-loss limit and kill switch: halt, and flatten once per halt."""
        if not self.risk.check_equity(self.broker.equity()) or self._halt_flattened:
            return
        if self._live or self.broker.position_count():
            self.log(f"{ts:%H:%M} HALT: {self.risk.halt_reason}; flattening")
            self._flatten(ts, "halt")  # raises if the venue is not flat, so it is retried
        self._halt_flattened = True

    def heartbeat(self, ts: datetime) -> None:
        """Between bars (live): sync with the venue and enforce halts without waiting for data."""
        if self.day is None:
            return
        for trade in self.broker.poll(ts):
            self._record_close(trade)
        self._enforce_halt(ts)

    def force_flatten(self, ts: datetime, reason: str = "flatten") -> None:
        """Close everything now, regardless of whether a bar arrived (live safety net).

        A live broker is always told to flatten, whatever this process believes
        it holds, so positions it lost track of are closed too.
        """
        if self._live or self.broker.position_count():
            self._flatten(ts, reason)
        self._flattened_today = True

    def _prices(self) -> dict[str, float]:
        return {s: st.bars[-1].close for s, st in self.states.items() if st.bars}

    def _flatten(self, ts: datetime, reason: str) -> None:
        for trade in self.broker.flatten_all(ts, reason, self._prices()):
            self._record_close(trade)

    def _record_close(self, trade: Trade) -> None:
        self.risk.on_trade_closed(trade)
        self.journal.trade(trade)
        self.log(
            f"{trade.exit_ts:%H:%M} CLOSE {trade.symbol} {trade.side} x{trade.qty} "
            f"{trade.exit_reason} @ {trade.exit_price:.2f}  P&L {trade.pnl:+,.2f} ({trade.r_multiple:+.2f}R)"
        )

    def _decide(self, signal: Signal, stage: str, approved: bool, reason: str, **extra) -> None:
        self.journal.decision(
            {
                "ts": signal.ts.isoformat(),
                "symbol": signal.symbol,
                "side": signal.side,
                "setup": signal.setup,
                "stage": stage,
                "approved": approved,
                "reason": reason,
                **extra,
            }
        )

    def _handle(self, signal: Signal, st: SymbolState) -> None:
        if len(st.daily) < self.cfg.strategy.warmup_days:
            return
        ok, brief_mult, why = self.brief.allows(signal)
        if not ok:
            self._decide(signal, "brief", False, why)
            return
        equity = self.broker.equity()
        check = dict(
            equity=equity,
            open_positions=self.broker.position_count(),
            open_symbols=self.broker.open_symbols(),
            avg_dollar_volume=st.avg_dollar_volume,
        )
        decision = self.risk.check(signal, size_multiplier=brief_mult, **check)
        if not decision.approved:
            self._decide(signal, "risk", False, decision.reason)
            return
        mult, gate_note = brief_mult, ""
        if self.desk is not None and self.cfg.desk.intraday_gate:
            gate = self.desk.gate(
                signal,
                st.snapshot(),
                self.brief,
                qty=decision.qty,
                risk_dollars=decision.risk_dollars,
                day_state={
                    "trades_today": self.risk.trades_today,
                    "consecutive_losses": self.risk.consecutive_losses,
                    "open_positions": self.broker.position_count(),
                    "day_pnl_pct": round((equity / self.risk.day_start_equity - 1.0) * 100.0, 3)
                    if self.risk.day_start_equity
                    else 0.0,
                },
            )
            if not gate.approved:
                self._decide(signal, "gate", False, gate.reason)
                return
            gate_note = gate.reason
            if gate.size_multiplier < 1.0:
                mult = brief_mult * gate.size_multiplier
                decision = self.risk.check(signal, size_multiplier=mult, **check)
                if not decision.approved:
                    self._decide(signal, "risk", False, decision.reason)
                    return
        if self.now_fn is not None and self.max_signal_age_seconds is not None:
            age = (self.now_fn() - signal.ts).total_seconds()
            if age > self.max_signal_age_seconds:
                self._decide(signal, "stale", False, f"signal was {age:.0f}s old by the time it cleared the gate")
                return
        self._order_seq += 1
        order = Order(
            id=f"desk-{signal.ts:%Y%m%d-%H%M}-{signal.symbol}-{self._order_seq}",
            symbol=signal.symbol,
            side=signal.side,
            qty=decision.qty,
            stop=round(signal.stop, 2),
            target=round(signal.target, 2),
            setup=signal.setup,
            created_ts=signal.ts,
            ref_entry=signal.entry,
            meta={"reason": signal.reason},
        )
        try:
            self.broker.submit(order)
        except Exception as exc:  # venue rejections must not kill the session
            self._decide(signal, "broker", False, f"order rejected: {exc}")
            self.log(f"{signal.ts:%H:%M} ORDER REJECTED {signal.symbol}: {exc}")
            return
        self.risk.on_order_submitted()
        self._decide(
            signal, "order", True, signal.reason, qty=decision.qty, entry_ref=round(signal.entry, 2),
            stop=order.stop, target=order.target, size_multiplier=round(mult, 2),
            risk_dollars=round(decision.risk_dollars, 2), gate=gate_note,
        )
        self.log(
            f"{signal.ts:%H:%M} ORDER {signal.symbol} {signal.side} x{decision.qty} [{signal.setup}] "
            f"ref {signal.entry:.2f} stop {order.stop:.2f} target {order.target:.2f} (size x{mult:.2f})"
        )

    # ---- batch driver ------------------------------------------------------
    def run(self, bars: Iterable[Bar]) -> dict:
        """Run over bars sorted by (timestamp, symbol) and return summary stats."""
        for _, group in groupby(bars, key=lambda b: b.ts):
            self.process(list(group))
        self.finish()
        return self.stats()

    def stats(self) -> dict:
        return compute_stats(self.journal.trades, self.journal.daily_equity, self._starting_equity)
