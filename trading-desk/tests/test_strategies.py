import pytest

from desk.config import StrategyConfig
from desk.indicators import SymbolState
from desk.strategies import OpeningRangeBreakout, VwapPullback

from helpers import DAY, bar


def run(strategy, bars):
    st = SymbolState("AAA", 5, 15)
    st.start_day(DAY)
    out = []
    for b in bars:
        st.update(b)
        out += strategy.on_bar(st, b)
    return out


def opening_range():
    return [
        bar(mm=30, o=100, h=100.6, l=99.6, c=100.2, v=1000),
        bar(mm=35, o=100.2, h=100.8, l=99.9, c=100.4, v=1000),
        bar(mm=40, o=100.4, h=101.0, l=100.0, c=100.6, v=1000),
    ]  # range 99.6 - 101.0


def test_orb_long_fires_once_on_a_volume_breakout():
    cfg = StrategyConfig()
    bars = opening_range() + [
        bar(mm=45, o=100.6, h=101.6, l=100.5, c=101.5, v=3000),
        bar(mm=50, o=101.5, h=102.4, l=101.4, c=102.3, v=4000),
    ]
    sigs = run(OpeningRangeBreakout(cfg), bars)
    assert len(sigs) == 1
    s = sigs[0]
    assert (s.side, s.setup, s.entry) == ("long", "orb", 101.5)
    assert s.ts.hour == 9 and s.ts.minute == 50  # the bar's close time
    assert s.stop < s.entry < s.target
    assert s.reward_risk == pytest.approx(cfg.orb_r_multiple)


def test_orb_needs_volume_and_respects_cutoff():
    quiet = opening_range() + [bar(mm=45, o=100.6, h=101.6, l=100.5, c=101.5, v=1000)]
    assert run(OpeningRangeBreakout(StrategyConfig()), quiet) == []
    late = opening_range() + [bar(hh=11, mm=30, o=100.6, h=101.6, l=100.5, c=101.5, v=9000)]
    assert run(OpeningRangeBreakout(StrategyConfig()), late) == []


def test_orb_short_mirror():
    bars = opening_range() + [bar(mm=45, o=100.0, h=100.1, l=98.9, c=99.0, v=5000)]
    sigs = run(OpeningRangeBreakout(StrategyConfig()), bars)
    assert len(sigs) == 1 and sigs[0].side == "short"
    assert sigs[0].target < sigs[0].entry < sigs[0].stop


def test_no_orb_signal_inside_the_range():
    bars = opening_range() + [bar(mm=45, o=100.5, h=100.9, l=100.1, c=100.7, v=9000)]
    assert run(OpeningRangeBreakout(StrategyConfig()), bars) == []


def trend_with_pullback(direction=1):
    """Steady trend from the open, a three-bar dip toward VWAP, then a resumption bar."""
    bars, price, minutes = [], 100.0, 0

    def add(delta, wick=0.05, v=1000):
        nonlocal price, minutes
        o, c = price, price + direction * delta
        hh, mm = divmod(9 * 60 + 30 + minutes, 60)
        bars.append(bar(hh=hh, mm=mm, o=o, h=max(o, c) + wick, l=min(o, c) - wick, c=c, v=v))
        price, minutes = c, minutes + 5

    for _ in range(10):  # 09:30-10:20, trending
        add(0.30)
    for _ in range(3):  # pullback toward VWAP
        add(-0.45)
    add(0.60)  # resumption: closes back through EMA9 and the prior bar's extreme
    return bars


@pytest.mark.parametrize("direction,side", [(1, "long"), (-1, "short")])
def test_vwap_pullback_fires_with_trend(direction, side):
    cfg = StrategyConfig()
    sigs = run(VwapPullback(cfg), trend_with_pullback(direction))
    assert [s.side for s in sigs] == [side]
    s = sigs[0]
    assert s.setup == "vwap_pullback" and s.reward_risk == pytest.approx(cfg.vwap_r_multiple)
    assert (s.stop < s.entry < s.target) if direction == 1 else (s.target < s.entry < s.stop)


def test_vwap_pullback_respects_time_window():
    cfg = StrategyConfig()
    from datetime import time

    cfg.vwap_first_entry = time(11, 0)
    assert run(VwapPullback(cfg), trend_with_pullback(1)) == []
