from desk.indicators import SymbolState, atr, ema, rsi, vwap

from helpers import DAY, bar


def test_ema_seeds_with_first_value_and_tracks():
    assert ema([], 9) == []
    out = ema([10, 10, 10, 20], 3)
    assert out[:3] == [10, 10, 10]
    assert out[3] == 15  # k = 0.5


def test_rsi_bounds():
    assert rsi([1, 2, 3], 14) is None
    assert rsi(list(range(1, 40)), 14) == 100.0
    falling = rsi(list(range(40, 1, -1)), 14)
    assert falling is not None and falling < 1


def test_vwap_and_atr():
    bars = [bar(o=10, h=12, l=8, c=10, v=100), bar(mm=35, o=10, h=22, l=18, c=20, v=300)]
    assert vwap(bars) == (10 * 100 + 20 * 300) / 400
    assert vwap([bar(v=0)]) is None
    assert atr([bar(o=10, h=12, l=8, c=10)], 14) == 4


def test_symbol_state_session_metrics():
    st = SymbolState("AAA", tf_minutes=5, or_minutes=15)
    st.start_day(DAY)
    st.update(bar(mm=30, o=100, h=101, l=99.5, c=100.5, v=1000))
    assert not st.or_done
    st.update(bar(mm=35, o=100.5, h=102, l=100, c=101.5, v=1000))
    st.update(bar(mm=40, o=101.5, h=101.8, l=99, c=100, v=1000))
    assert st.or_done and st.or_high == 102 and st.or_low == 99
    assert 99 < st.vwap < 102
    st.update(bar(mm=45, o=100, h=110, l=100, c=109, v=1000))
    assert st.or_high == 102  # opening range is frozen after the window


def test_daily_rollover_gap_and_rvol():
    st = SymbolState("AAA")
    from datetime import date

    days = [date(2026, 5, 25), date(2026, 5, 26), date(2026, 5, 27), date(2026, 5, 28)]
    for d in days:
        st.start_day(d)
        st.update(bar(o=100, h=101, l=99, c=100, v=1000, day=d))
        st.end_day()
    assert len(st.daily) == 4 and st.prev_close == 100
    st.start_day(DAY)
    assert st.rvol is None  # no bars yet today
    st.update(bar(o=103, c=103, v=3000))
    assert round(st.gap_pct, 2) == 3.0
    assert st.rvol == 3.0
    assert st.daily_atr == 2
