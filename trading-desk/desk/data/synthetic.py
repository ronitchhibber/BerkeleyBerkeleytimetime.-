"""Seeded synthetic intraday bars for offline runs and tests.

This exists to exercise the machinery end to end without keys or a network.
It is NOT a market model: results on it say nothing about real-world edge.
"""

from __future__ import annotations

import math
import random
from datetime import date, datetime, timedelta

from ..models import ET, SESSION_CLOSE, SESSION_OPEN, Bar

_BASE_PRICES = {
    "SPY": 520.0, "QQQ": 450.0, "AAPL": 210.0, "MSFT": 430.0, "NVDA": 125.0,
    "AMD": 160.0, "TSLA": 240.0, "META": 510.0, "AMZN": 185.0, "GOOGL": 170.0,
}


def trading_days(end: date, count: int) -> list[date]:
    """The `count` most recent weekdays up to and including `end` (no holiday calendar)."""
    days: list[date] = []
    d = end
    while len(days) < count:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    return list(reversed(days))


def generate_bars(
    symbols: list[str],
    days: list[date],
    *,
    tf_minutes: int = 5,
    seed: int = 7,
    trend_prob: float = 0.0,
    catalyst_prob: float = 0.08,
    reversion: float = 0.0,
) -> list[Bar]:
    """Bars for every symbol and day, sorted by (timestamp, symbol).

    The default is a driftless random walk with occasional large gaps: there is
    nothing to predict in it, so a correct backtest should lose roughly its
    trading costs. `trend_prob` (share of sessions with a persistent drift, which
    also makes gap days tend to continue) and `reversion` (per-bar pull back
    toward the open) exist to stress the strategies in tests.
    """
    session_minutes = (SESSION_CLOSE.hour * 60 + SESSION_CLOSE.minute) - (SESSION_OPEN.hour * 60 + SESSION_OPEN.minute)
    n_bars = session_minutes // tf_minutes
    out: list[Bar] = []
    for symbol in symbols:
        rng = random.Random(f"{seed}:{symbol}")
        price = _BASE_PRICES.get(symbol, 40.0 + rng.random() * 200.0)
        base_volume = rng.uniform(3e5, 1.2e6)  # shares per 5-minute bar at midday
        daily_vol = rng.uniform(0.012, 0.03)  # daily return volatility
        for day in days:
            catalyst = rng.random() < catalyst_prob
            gap = rng.gauss(0, 0.004) + (rng.choice([-1, 1]) * rng.uniform(0.02, 0.07) if catalyst else 0.0)
            price *= 1.0 + gap
            regime = rng.random()
            follow = rng.random() < 0.65
            magnitude = rng.uniform(0.5, 1.5)
            sign = rng.choice([-1, 1])
            if catalyst and trend_prob > 0:
                drift_day = math.copysign(magnitude * daily_vol, gap) * (1 if follow else -1)
            elif regime < trend_prob:
                drift_day = sign * magnitude * daily_vol
            else:
                drift_day = 0.0
            vol_scale = (2.2 if catalyst else 1.0) * rng.uniform(0.8, 1.3)
            anchor = price
            start = datetime.combine(day, SESSION_OPEN, tzinfo=ET)
            for i in range(n_bars):
                x = i / max(n_bars - 1, 1)
                u_shape = 1.0 + 1.6 * (2 * x - 1) ** 2  # busy open and close, quiet lunch
                # 1.606 = sqrt(mean(u_shape^2)): keeps the day's total volatility at daily_vol
                sigma = daily_vol / math.sqrt(n_bars) * u_shape / 1.606 * (1.4 if catalyst else 1.0)
                revert = 0.0 if abs(drift_day) > 0.5 * daily_vol else -reversion * (price / anchor - 1.0)
                ret = drift_day / n_bars + revert + rng.gauss(0, sigma)
                o = price
                c = max(o * (1.0 + ret), 0.5)
                wiggle = abs(rng.gauss(0, sigma * 0.6)) * o
                h = max(o, c) + wiggle * rng.random()
                l = max(min(o, c) - wiggle * rng.random(), 0.25)
                volume = base_volume * u_shape * vol_scale * (1.0 + 4.0 * abs(ret) / max(sigma, 1e-9) / 6.0)
                volume *= rng.uniform(0.7, 1.3)
                out.append(
                    Bar(
                        symbol=symbol,
                        ts=start + timedelta(minutes=i * tf_minutes),
                        open=round(o, 4),
                        high=round(h, 4),
                        low=round(l, 4),
                        close=round(c, 4),
                        volume=float(int(volume)),
                    )
                )
                price = c
    out.sort(key=lambda b: (b.ts, b.symbol))
    return out


def synthetic_news(symbol: str, gap_pct: float | None) -> list[dict]:
    """Placeholder headlines so the catalyst seat has something to grade offline."""
    if gap_pct is None or abs(gap_pct) < 2.0:
        return []
    direction = "higher" if gap_pct > 0 else "lower"
    return [
        {
            "headline": f"[synthetic] {symbol} gaps {direction} {abs(gap_pct):.1f}% on simulated catalyst",
            "source": "synthetic",
            "synthetic": True,
        }
    ]
