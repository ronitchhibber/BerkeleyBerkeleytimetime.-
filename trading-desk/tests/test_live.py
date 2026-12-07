from datetime import date, datetime, timedelta

from desk.broker.paper import PaperBroker
from desk.config import Config
from desk.data import generate_bars, trading_days
from desk.engine import Engine
from desk.live import run_session
from desk.models import ET

SYMBOLS = ["SPY", "NVDA", "TSLA"]
TODAY = date(2026, 6, 26)


class FakeClock:
    """Wall clock that only moves when the loop sleeps."""

    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def session(start_hh, start_mm, *, close="16:00", is_open=True, all_bars=None, drop_after=None):
    cfg = Config(symbols=SYMBOLS)
    all_bars = all_bars or generate_bars(SYMBOLS, trading_days(TODAY, 9), seed=4, trend_prob=1.0)
    clock = FakeClock(datetime(2026, 6, 26, start_hh, start_mm, tzinfo=ET))
    logs = []
    engine = Engine(cfg, PaperBroker(cfg.broker), log=logs.append)

    def fetch(start, end):
        cutoff = drop_after or end
        return [b for b in all_bars if start <= b.ts < end and b.ts < cutoff]

    def venue_clock():
        return {"is_open": is_open and clock.now.time() >= datetime(2026, 6, 26, 9, 30).time(),
                "next_open": "2026-06-26T09:30:00-04:00" if is_open else "2026-06-29T09:30:00-04:00",
                "next_close": f"2026-06-26T{close}:00-04:00"}

    traded = run_session(cfg, engine, fetch_bars=fetch, clock_fn=venue_clock, now_fn=clock, sleep_fn=clock.sleep,
                         poll_seconds=60, log=logs.append)
    return traded, engine, logs, cfg


def test_full_session_waits_for_open_trades_and_ends_flat():
    traded, engine, logs, _ = session(9, 0)
    assert traded and any("waiting for the open" in m for m in logs)
    assert engine.journal.trades, "trend day should produce trades"
    assert engine.broker.position_count() == 0
    assert len(engine.days) == 1 and engine.days[0].day == "2026-06-26"
    for t in engine.journal.trades:
        assert t.entry_ts.date() == TODAY and t.exit_ts.hour < 16


def test_only_completed_bars_are_processed_and_none_twice():
    seen = []
    traded, engine, _, _ = session(9, 30)
    for st in engine.states.values():
        seen.append(len(st.daily))
    # 8 warm-up sessions + today, each recorded once
    assert set(seen) == {9}


def test_closed_market_returns_false_without_trading():
    traded, engine, logs, _ = session(10, 0, is_open=False)
    assert traded is False and not engine.days and any("closed today" in m for m in logs)


def test_half_day_pulls_in_cutoffs():
    traded, engine, _, cfg = session(9, 30, close="13:00")
    assert traded
    assert (cfg.risk.flatten_at.hour, cfg.risk.flatten_at.minute) == (12, 55)
    assert (cfg.risk.last_entry.hour, cfg.risk.last_entry.minute) == (12, 30)
    assert all(t.exit_ts.hour < 13 for t in engine.journal.trades)
    assert engine.broker.position_count() == 0


def test_wall_clock_flatten_fires_when_data_stops():
    # The feed dies at 11:00; open positions must still be closed at flatten time.
    cutoff = datetime(2026, 6, 26, 11, 0, tzinfo=ET)
    traded, engine, _, _ = session(9, 30, drop_after=cutoff)
    assert traded and engine.broker.position_count() == 0
    late = [t for t in engine.journal.trades if t.exit_reason == "flatten"]
    for t in late:
        assert (t.exit_ts.hour, t.exit_ts.minute) >= (15, 55)


def test_late_start_replays_the_morning_without_trading_it():
    # Started at 11:02: bars from 09:30-10:55 are history and must not become orders now.
    traded, engine, _, _ = session(11, 2)
    assert traded
    stale = [d for d in engine.journal.decisions if d["stage"] == "stale"]
    assert stale, "morning signals should be logged as stale"
    assert all(d["ts"] < "2026-06-26T11:00" for d in stale)
    orders = [d for d in engine.journal.decisions if d["approved"]]
    assert all(d["ts"] >= "2026-06-26T11:00" for d in orders)
    assert all((t.entry_ts.hour, t.entry_ts.minute) >= (11, 0) for t in engine.journal.trades)


def test_loop_survives_errors_and_retries_a_failed_flatten():
    from desk.config import Config as _Config
    from test_engine import FakeVenue

    cfg = _Config(symbols=SYMBOLS)
    all_bars = generate_bars(SYMBOLS, trading_days(TODAY, 9), seed=4, trend_prob=1.0)
    clock = FakeClock(datetime(2026, 6, 26, 9, 30, tzinfo=ET))
    logs = []
    venue = FakeVenue(cfg.broker)
    venue.fail_flattens = 2
    engine = Engine(cfg, venue, log=logs.append)
    boom = {"left": 3}
    real_poll = venue.poll

    def flaky_poll(ts):
        if ts.hour == 10 and boom["left"] > 0:
            boom["left"] -= 1
            raise ConnectionError("venue unreachable")
        return real_poll(ts)

    venue.poll = flaky_poll

    def fetch(start, end):
        return [b for b in all_bars if start <= b.ts < end]

    def venue_clock():
        return {"is_open": True, "next_open": "2026-06-29T09:30:00-04:00", "next_close": "2026-06-26T16:00:00-04:00"}

    traded = run_session(cfg, engine, fetch_bars=fetch, clock_fn=venue_clock, now_fn=clock, sleep_fn=clock.sleep,
                         poll_seconds=60, log=logs.append)
    assert traded and boom["left"] == 0
    assert sum("loop error, continuing: ConnectionError" in m for m in logs) == 3
    # Two flatten attempts fail (whichever path makes them: the closing bar or the wall clock) ...
    assert sum("flatten incomplete" in m for m in logs) == 2
    # ... and the third succeeds.
    assert venue.flatten_calls >= 3 and venue.position_count() == 0
    assert not any("without a confirmed flatten" in m for m in logs)
    assert len(engine.days) == 1


def test_session_that_never_confirms_flat_says_so_loudly():
    from desk.config import Config as _Config
    from test_engine import FakeVenue

    cfg = _Config(symbols=SYMBOLS)
    all_bars = generate_bars(SYMBOLS, trading_days(TODAY, 9), seed=4, trend_prob=1.0)
    clock = FakeClock(datetime(2026, 6, 26, 15, 40, tzinfo=ET))
    logs = []
    venue = FakeVenue(cfg.broker)
    venue.fail_flattens = 10_000
    engine = Engine(cfg, venue, log=logs.append)
    traded = run_session(
        cfg, engine, fetch_bars=lambda a, b: [x for x in all_bars if a <= x.ts < b],
        clock_fn=lambda: {"is_open": True, "next_close": "2026-06-26T16:00:00-04:00"},
        now_fn=clock, sleep_fn=clock.sleep, poll_seconds=60, log=logs.append,
    )
    assert traded and any("CHECK THE ACCOUNT FOR OPEN POSITIONS" in m for m in logs)
