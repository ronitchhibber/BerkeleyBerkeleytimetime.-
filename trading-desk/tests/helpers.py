from datetime import date, datetime, timedelta

from desk.models import ET, Bar, Signal

DAY = date(2026, 6, 1)  # a Monday


def bar(symbol="AAA", hh=9, mm=30, o=100.0, h=None, l=None, c=None, v=10_000, day=DAY) -> Bar:
    c = o if c is None else c
    h = max(o, c) if h is None else h
    l = min(o, c) if l is None else l
    return Bar(symbol, datetime(day.year, day.month, day.day, hh, mm, tzinfo=ET), o, h, l, c, float(v))


def ts(hh, mm, day=DAY) -> datetime:
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=ET)


def signal(symbol="AAA", side="long", entry=100.0, stop=99.0, target=102.0, hh=10, mm=0, setup="orb", day=DAY) -> Signal:
    return Signal(symbol, side, setup, ts(hh, mm, day), entry, stop, target, "test", {})


def flat_days(symbol="AAA", n=6, price=100.0, volume=1_000_000, start=date(2026, 5, 18)) -> list[Bar]:
    """`n` quiet weekday sessions of 78 five-minute bars for warm-up."""
    out, d = [], start
    while len({b.ts.date() for b in out}) < n:
        if d.weekday() < 5:
            t = datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET)
            for i in range(78):
                out.append(Bar(symbol, t + timedelta(minutes=5 * i), price, price + 0.2, price - 0.2, price, float(volume)))
        d += timedelta(days=1)
    return out
