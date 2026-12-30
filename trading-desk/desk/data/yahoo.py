"""Intraday bars from Yahoo Finance's public chart endpoint (no API key).

Unofficial and best-effort: fine for research on recent sessions, not a feed to
trade real money from. Yahoo serves 5-minute bars for roughly the last 60 days.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable

from ..http import Transport, request_json
from ..models import ET, SESSION_CLOSE, SESSION_OPEN, Bar

HOSTS = ("https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com")
MAX_DAYS = {1: 7, 5: 60, 15: 60}  # what the endpoint serves per bar size


def parse_chart(symbol: str, payload: dict, tf_minutes: int, now: datetime) -> list[Bar]:
    """Turn one chart response into regular-session bars that have fully closed."""
    chart = (payload or {}).get("chart") or {}
    if chart.get("error"):
        raise ValueError(f"Yahoo error for {symbol}: {chart['error']}")
    results = chart.get("result") or []
    if not results or not results[0].get("timestamp"):
        return []
    result = results[0]
    quote = result["indicators"]["quote"][0]
    step = tf_minutes * 60
    bars: list[Bar] = []
    for i, epoch in enumerate(result["timestamp"]):
        if epoch % step:  # the live quote stamp at the end is not a bar
            continue
        values = [quote[k][i] for k in ("open", "high", "low", "close", "volume")]
        if any(v is None for v in values):
            continue
        ts = datetime.fromtimestamp(epoch, timezone.utc).astimezone(ET)
        if not (SESSION_OPEN <= ts.time() < SESSION_CLOSE) or ts + timedelta(minutes=tf_minutes) > now:
            continue
        o, h, l, c, v = values
        if min(o, h, l, c) <= 0:
            continue
        bars.append(Bar(symbol=symbol, ts=ts, open=o, high=max(h, o, c), low=min(l, o, c), close=c, volume=float(v)))
    return bars


def fetch_bars(
    symbols: list[str],
    *,
    days: int = 60,
    tf_minutes: int = 5,
    transport: Transport | None = None,
    now_fn: Callable[[], datetime] = lambda: datetime.now(ET),
    sleep: Callable[[float], None] | None = None,
) -> list[Bar]:
    """Bars for the last `days` calendar-capped sessions, sorted by (timestamp, symbol)."""
    if tf_minutes not in MAX_DAYS:
        raise ValueError(f"Yahoo has no {tf_minutes}-minute bars; use 1, 5 or 15")
    span = min(days, MAX_DAYS[tf_minutes])
    now = now_fn()
    kwargs = {"sleep": sleep} if sleep else {}
    out: list[Bar] = []
    for symbol in symbols:
        params = {"interval": f"{tf_minutes}m", "range": f"{span}d", "includePrePost": "false"}
        last: Exception | None = None
        for host in HOSTS:
            try:
                payload = request_json(
                    "GET", f"{host}/v8/finance/chart/{symbol}", params=params,
                    headers={"User-Agent": "Mozilla/5.0"}, retries=2, transport=transport, **kwargs,
                )
                out.extend(parse_chart(symbol, payload, tf_minutes, now))
                last = None
                break
            except Exception as exc:  # try the other host before giving up on the symbol
                last = exc
        if last is not None:
            raise RuntimeError(f"could not fetch {symbol} from Yahoo: {last}") from last
    out.sort(key=lambda b: (b.ts, b.symbol))
    return out


def complete_sessions(bars: list[Bar], *, now: datetime, min_bars: int = 30) -> list[Bar]:
    """Drop the session in progress (and stub days), so every day kept is a finished one."""
    counts: dict = {}
    last_ts: dict = {}
    for b in bars:
        counts[b.ts.date()] = counts.get(b.ts.date(), 0) + 1
        last_ts[b.ts.date()] = max(last_ts.get(b.ts.date(), b.ts), b.ts)
    symbols = max(1, len({b.symbol for b in bars}))
    keep = set()
    for day, n in counts.items():
        finished = day < now.date() or now.time() >= SESSION_CLOSE
        if finished and n / symbols >= min_bars:
            keep.add(day)
    return [b for b in bars if b.ts.date() in keep]


def parse_daily(symbol: str, payload: dict) -> list[dict]:
    """Turn one daily chart response into rows of day, open, high, low, close and the
    dividend that went ex that day (0.0 when none). Prices are split-adjusted by Yahoo."""
    chart = (payload or {}).get("chart") or {}
    if chart.get("error"):
        raise ValueError(f"Yahoo error for {symbol}: {chart['error']}")
    results = chart.get("result") or []
    if not results or not results[0].get("timestamp"):
        return []
    result = results[0]
    quote = result["indicators"]["quote"][0]
    paid: dict[str, float] = {}
    for event in ((result.get("events") or {}).get("dividends") or {}).values():
        day = datetime.fromtimestamp(event["date"], timezone.utc).astimezone(ET).date().isoformat()
        paid[day] = paid.get(day, 0.0) + float(event["amount"])
    rows = {}
    for i, epoch in enumerate(result["timestamp"]):
        values = [quote[k][i] for k in ("open", "high", "low", "close")]
        if any(v is None for v in values) or min(values) <= 0:
            continue
        day = datetime.fromtimestamp(epoch, timezone.utc).astimezone(ET).date().isoformat()
        o, h, l, c = values
        rows[day] = {"day": day, "open": o, "high": max(h, o, c), "low": min(l, o, c), "close": c,
                     "dividend": paid.get(day, 0.0)}
    return [rows[d] for d in sorted(rows)]


def fetch_daily(
    symbols: list[str],
    *,
    years: int = 10,
    transport: Transport | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, list[dict]]:
    """Daily bars per symbol for the last `years` years, oldest first."""
    kwargs = {"sleep": sleep} if sleep else {}
    out: dict[str, list[dict]] = {}
    for symbol in symbols:
        params = {"interval": "1d", "range": f"{years}y", "events": "div", "includePrePost": "false"}
        last: Exception | None = None
        for host in HOSTS:
            try:
                payload = request_json(
                    "GET", f"{host}/v8/finance/chart/{symbol}", params=params,
                    headers={"User-Agent": "Mozilla/5.0"}, retries=2, transport=transport, **kwargs,
                )
                out[symbol] = parse_daily(symbol, payload)
                last = None
                break
            except Exception as exc:  # try the other host before giving up on the symbol
                last = exc
        if last is not None:
            raise RuntimeError(f"could not fetch {symbol} from Yahoo: {last}") from last
    return out
