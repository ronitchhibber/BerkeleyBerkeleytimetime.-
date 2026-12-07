"""Real-time session loop: polls bars and feeds the same engine the backtest uses."""

from __future__ import annotations

import time as _time
from datetime import datetime, timedelta
from itertools import groupby
from typing import Callable

from .broker.alpaca import _parse_ts
from .config import Config
from .engine import Engine
from .models import ET, Bar


def _sleep_until(target: datetime, now_fn, sleep_fn, log) -> None:
    while True:
        remaining = (target - now_fn()).total_seconds()
        if remaining <= 0:
            return
        sleep_fn(min(remaining, 60.0))


def run_session(
    cfg: Config,
    engine: Engine,
    *,
    fetch_bars: Callable[[datetime, datetime], list[Bar]],
    clock_fn: Callable[[], dict],
    now_fn: Callable[[], datetime] = lambda: datetime.now(ET),
    sleep_fn: Callable[[float], None] = _time.sleep,
    poll_seconds: float = 15.0,
    settle_seconds: float = 5.0,
    max_bar_age_seconds: float = 120.0,
    history_days: int = 21,
    log: Callable[[str], None] = print,
) -> bool:
    """Trade one regular session. Returns False if the market is closed today.

    `fetch_bars(start, end)` returns bars sorted by (timestamp, symbol);
    `clock_fn()` returns the venue clock: is_open, next_open, next_close.

    A bar is read `settle_seconds` after it closes (so late prints are in it) and
    can only trigger an order within `max_bar_age_seconds` of its close. Older
    bars (session started mid-day, feed outage, a slow model call) update state
    but never trade: a signal from an hour ago is not an order for now.
    """
    tf = timedelta(minutes=cfg.strategy.timeframe_minutes)
    now = now_fn()
    today = now.date()
    clock = clock_fn()
    if not clock.get("is_open"):
        next_open = _parse_ts(clock.get("next_open"))
        if next_open is None or next_open.date() != today:
            log(f"market is closed today; next open {clock.get('next_open')}")
            return False
        log(f"waiting for the open at {next_open:%H:%M} ET")
        _sleep_until(next_open, now_fn, sleep_fn, log)
        clock = clock_fn()
    session_close = _parse_ts(clock.get("next_close")) or datetime.combine(today, cfg.risk.flatten_at, tzinfo=ET)
    session_open = datetime.combine(today, datetime.min.time(), tzinfo=ET).replace(hour=9, minute=30)

    # Shortened sessions: pull the entry cutoff and flatten time in ahead of the close.
    flatten_time = min(cfg.risk.flatten_at, (session_close - timedelta(minutes=5)).time())
    cfg.risk.flatten_at = flatten_time
    cfg.risk.last_entry = min(cfg.risk.last_entry, (session_close - timedelta(minutes=30)).time())
    flatten_dt = datetime.combine(today, flatten_time, tzinfo=ET)

    log(f"warming up on {history_days} days of history")
    history = fetch_bars(session_open - timedelta(days=history_days), session_open)
    engine.warm([b for b in history if b.ts.date() < today])

    engine.now_fn = now_fn
    engine.max_signal_age_seconds = max_bar_age_seconds  # measured from the signal bar's close

    last_ts: datetime | None = None
    flattened = False
    settle = timedelta(seconds=settle_seconds)
    try:
        while True:
            now = now_fn()
            # One bad iteration (venue 5xx, a model error, a malformed payload) must not
            # end the session while positions are open: log it and keep the loop alive.
            try:
                start = session_open if last_ts is None else last_ts + tf
                bars = fetch_bars(start, now) if start < now else []
                ready = [
                    b for b in bars
                    if b.ts.date() == today and b.ts + tf + settle <= now and (last_ts is None or b.ts > last_ts)
                ]
                for ts, group in groupby(ready, key=lambda b: b.ts):
                    last_ts = ts  # advance first: a group that fails is skipped, never replayed
                    age = (now_fn() - (ts + tf)).total_seconds()
                    engine.process(list(group), tradable=age <= max_bar_age_seconds)
                engine.heartbeat(now_fn())  # kill switch, loss limit and venue sync between bars
            except Exception as exc:
                log(f"loop error, continuing: {exc!r}")
            if not flattened and now >= flatten_dt:
                # Wall-clock safety net: flatten even if the closing bars never arrive.
                try:
                    engine.force_flatten(now, "flatten")
                    flattened = True
                except Exception as exc:
                    log(f"FLATTEN FAILED, retrying next cycle: {exc!r}")
            if now >= session_close:
                break
            sleep_fn(poll_seconds)
    except KeyboardInterrupt:
        log("interrupted. Open positions are NOT closed automatically here; run `python -m desk flatten` "
            "to close everything (venue-side bracket stops stay working in paper/live modes).")
        raise
    if not flattened:
        log("WARNING: the session ended without a confirmed flatten. CHECK THE ACCOUNT FOR OPEN POSITIONS "
            "and run `python -m desk flatten`.")
    try:
        engine.finish()
    except Exception as exc:
        log(f"end-of-session bookkeeping failed: {exc!r}")
    return True
