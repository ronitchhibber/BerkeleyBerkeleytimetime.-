"""Indicators: pure helpers plus the incremental per-symbol session state."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import date
from statistics import fmean

from .models import Bar


def ema(values: list[float], period: int) -> list[float]:
    """Exponential moving average, seeded with the first value."""
    if not values:
        return []
    k = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(out[-1] + k * (v - out[-1]))
    return out


def rsi(values: list[float], period: int = 14) -> float | None:
    """Wilder RSI of the last value, or None without enough data."""
    if len(values) <= period:
        return None
    gains = losses = 0.0
    for prev, cur in zip(values[:period], values[1 : period + 1]):
        change = cur - prev
        gains += max(change, 0.0)
        losses += max(-change, 0.0)
    avg_gain, avg_loss = gains / period, losses / period
    for prev, cur in zip(values[period:], values[period + 1 :]):
        change = cur - prev
        avg_gain = (avg_gain * (period - 1) + max(change, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-change, 0.0)) / period
    if avg_loss == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def true_range(bar: Bar, prev_close: float | None) -> float:
    if prev_close is None:
        return bar.high - bar.low
    return max(bar.high - bar.low, abs(bar.high - prev_close), abs(bar.low - prev_close))


def atr(bars: list[Bar], period: int = 14) -> float | None:
    """Wilder ATR over a bar list, or None when empty."""
    value: float | None = None
    prev_close: float | None = None
    for bar in bars:
        tr = true_range(bar, prev_close)
        value = tr if value is None else (value * (period - 1) + tr) / period
        prev_close = bar.close
    return value


def vwap(bars: list[Bar]) -> float | None:
    pv = sum((b.high + b.low + b.close) / 3.0 * b.volume for b in bars)
    vol = sum(b.volume for b in bars)
    return pv / vol if vol > 0 else None


@dataclass(slots=True)
class DayStat:
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: float


class SymbolState:
    """Everything the strategies need about one symbol, updated bar by bar.

    Daily history, the intraday volume profile and ATR persist across sessions;
    VWAP, EMAs and the opening range reset each session.
    """

    def __init__(self, symbol: str, tf_minutes: int = 5, or_minutes: int = 15):
        self.symbol = symbol
        self.tf_minutes = tf_minutes
        self.or_bars = max(1, or_minutes // tf_minutes)
        self.daily: deque[DayStat] = deque(maxlen=30)
        self._vol_profiles: deque[list[float]] = deque(maxlen=10)
        self._move_profiles: deque[list[float]] = deque(maxlen=14)
        self.prev_session: list[Bar] = []  # the previous session's bars, for close-to-open ideas
        self.atr: float | None = None
        self.day: date | None = None
        self._reset_session()

    def _reset_session(self) -> None:
        self.bars: list[Bar] = []
        self._cum_pv = 0.0
        self._cum_vol = 0.0
        self._cum_vols: list[float] = []
        self.vwap: float | None = None
        self.vwap_hist: list[float] = []
        self.ema9: float | None = None
        self.ema20: float | None = None
        self.or_high: float | None = None
        self.or_low: float | None = None
        self.flags: dict = {}

    # ---- session lifecycle -------------------------------------------------
    def start_day(self, day: date) -> None:
        if self.day is not None and self.bars:
            self.end_day()
        self.day = day
        self._reset_session()

    def end_day(self) -> None:
        if not self.bars or self.day is None:
            return
        self.daily.append(
            DayStat(
                day=self.day,
                open=self.bars[0].open,
                high=max(b.high for b in self.bars),
                low=min(b.low for b in self.bars),
                close=self.bars[-1].close,
                volume=self._cum_vol,
            )
        )
        self._vol_profiles.append(list(self._cum_vols))
        self.prev_session = list(self.bars)
        day_open = self.bars[0].open
        self._move_profiles.append([abs(b.close / day_open - 1.0) for b in self.bars] if day_open > 0 else [])
        self._reset_session()
        self.day = None

    def update(self, bar: Bar) -> None:
        prev_close = self.bars[-1].close if self.bars else None
        tr = true_range(bar, prev_close)
        self.atr = tr if self.atr is None else (self.atr * 13 + tr) / 14
        self.bars.append(bar)
        typical = (bar.high + bar.low + bar.close) / 3.0
        self._cum_pv += typical * bar.volume
        self._cum_vol += bar.volume
        self._cum_vols.append(self._cum_vol)
        if self._cum_vol > 0:
            self.vwap = self._cum_pv / self._cum_vol
        self.vwap_hist.append(self.vwap if self.vwap is not None else bar.close)
        self.ema9 = bar.close if self.ema9 is None else self.ema9 + (2 / 10) * (bar.close - self.ema9)
        self.ema20 = bar.close if self.ema20 is None else self.ema20 + (2 / 21) * (bar.close - self.ema20)
        if len(self.bars) == self.or_bars:
            window = self.bars[: self.or_bars]
            self.or_high = max(b.high for b in window)
            self.or_low = min(b.low for b in window)

    # ---- derived values ----------------------------------------------------
    @property
    def or_done(self) -> bool:
        return self.or_high is not None

    @property
    def prev_close(self) -> float | None:
        return self.daily[-1].close if self.daily else None

    @property
    def gap_pct(self) -> float | None:
        if not self.bars or self.prev_close is None or self.prev_close <= 0:
            return None
        return (self.bars[0].open / self.prev_close - 1.0) * 100.0

    @property
    def daily_atr(self) -> float | None:
        days = list(self.daily)[-14:]
        return fmean(d.high - d.low for d in days) if days else None

    @property
    def avg_dollar_volume(self) -> float | None:
        days = list(self.daily)[-20:]
        return fmean(d.close * d.volume for d in days) if days else None

    @property
    def trend_5d_pct(self) -> float | None:
        if len(self.daily) < 6:
            return None
        return (self.daily[-1].close / self.daily[-6].close - 1.0) * 100.0

    @property
    def rvol(self) -> float | None:
        """Today's cumulative volume vs. the average at the same time of day."""
        idx = len(self._cum_vols) - 1
        if idx < 0:
            return None
        prior = [p[idx] for p in self._vol_profiles if len(p) > idx and p[idx] > 0]
        if len(prior) < 3:
            return None
        return self._cum_vols[idx] / fmean(prior)

    def noise(self, idx: int, min_days: int = 5) -> float | None:
        """Average absolute move from the open at bar `idx`, over prior sessions."""
        prior = [p[idx] for p in self._move_profiles if len(p) > idx]
        return fmean(prior) if len(prior) >= min_days else None

    def typical_bar_volume(self, idx: int, min_days: int = 3) -> float | None:
        """Average volume of bar `idx` (same time of day) over prior sessions."""
        prior = [p[idx] - (p[idx - 1] if idx else 0.0) for p in self._vol_profiles if len(p) > idx]
        return fmean(prior) if len(prior) >= min_days else None

    def avg_bar_volume(self, exclude_last: bool = True) -> float | None:
        bars = self.bars[:-1] if exclude_last else self.bars
        return fmean(b.volume for b in bars) if bars else None

    def snapshot(self) -> dict:
        """Compact numeric view used as research/gate context."""
        last = self.bars[-1] if self.bars else None

        def r(x, n=4):
            return round(x, n) if isinstance(x, (int, float)) else None

        return {
            "symbol": self.symbol,
            "last": r(last.close) if last else None,
            "prev_close": r(self.prev_close),
            "gap_pct": r(self.gap_pct, 2),
            "vwap": r(self.vwap),
            "ema9": r(self.ema9),
            "ema20": r(self.ema20),
            "atr_intraday": r(self.atr),
            "atr_daily_pct": r(self.daily_atr / self.prev_close * 100.0, 2)
            if self.daily_atr and self.prev_close
            else None,
            "rvol": r(self.rvol, 2),
            "or_high": r(self.or_high),
            "or_low": r(self.or_low),
            "avg_dollar_volume": r(self.avg_dollar_volume, 0),
            "trend_5d_pct": r(self.trend_5d_pct, 2),
            "session_high": r(max(b.high for b in self.bars)) if self.bars else None,
            "session_low": r(min(b.low for b in self.bars)) if self.bars else None,
            "bars_today": len(self.bars),
        }
