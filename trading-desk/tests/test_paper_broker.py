import pytest

from desk.broker.paper import PaperBroker
from desk.config import BrokerConfig
from desk.models import Order

from helpers import bar, ts


def make(slip=0.0, be=0.0, cash=100_000.0):
    return PaperBroker(BrokerConfig(starting_cash=cash, slippage_bps=slip, breakeven_at_r=be))


def order(side="long", qty=100, stop=99.0, target=102.0, symbol="AAA"):
    return Order("o1", symbol, side, qty, stop, target, "orb", ts(10, 0), 100.0)


def test_entry_fills_at_next_bar_open_with_adverse_slippage():
    b = make(slip=10)  # 10 bps
    b.submit(order())
    assert b.position_count() == 1 and not b.positions
    b.on_bar(bar(hh=10, mm=0, o=100.0, h=100.5, l=99.8, c=100.2))
    pos = b.positions["AAA"]
    assert pos.entry_price == pytest.approx(100.10)
    assert b.equity() == pytest.approx(100_000 + (100.2 - 100.10) * 100)


def test_stop_wins_when_bar_touches_both_stop_and_target():
    b = make()
    b.submit(order())
    b.on_bar(bar(o=100, h=100.2, l=99.9, c=100))
    closed = b.on_bar(bar(mm=35, o=100, h=103, l=98, c=101))
    assert [t.exit_reason for t in closed] == ["stop"]
    assert closed[0].exit_price == 99.0 and closed[0].pnl == pytest.approx(-100.0)
    assert closed[0].r_multiple == pytest.approx(-1.0)
    assert b.cash == pytest.approx(99_900.0) and not b.positions


def test_gap_through_stop_fills_at_the_open_not_the_stop():
    b = make()
    b.submit(order())
    b.on_bar(bar(o=100, h=100.2, l=99.9, c=100))
    closed = b.on_bar(bar(mm=35, o=97.0, h=97.5, l=96.5, c=97))
    assert closed[0].exit_price == 97.0 and closed[0].r_multiple == pytest.approx(-3.0)


def test_target_is_a_limit_fill():
    b = make(slip=10)
    b.submit(order())
    b.on_bar(bar(o=100, h=100.2, l=99.9, c=100))
    closed = b.on_bar(bar(mm=35, o=100.5, h=102.5, l=100.4, c=102.2))
    assert closed[0].exit_reason == "target" and closed[0].exit_price == 102.0


def test_short_side_is_symmetric():
    b = make()
    b.submit(order(side="short", stop=101.0, target=98.0))
    b.on_bar(bar(o=100, h=100.1, l=99.9, c=100))
    closed = b.on_bar(bar(mm=35, o=100, h=100.2, l=97.5, c=98))
    assert closed[0].exit_reason == "target" and closed[0].pnl == pytest.approx(200.0)
    b.submit(order(side="short", stop=101.0, target=98.0))
    b.on_bar(bar(mm=40, o=100, h=100.1, l=99.9, c=100))
    closed = b.on_bar(bar(mm=45, o=100, h=101.5, l=99.5, c=101))
    assert closed[0].exit_reason == "stop" and closed[0].pnl == pytest.approx(-100.0)


def test_breakeven_stop_moves_after_one_r_and_applies_from_next_bar():
    b = make(be=1.0)
    b.submit(order())
    b.on_bar(bar(o=100, h=100.2, l=99.9, c=100))
    assert b.on_bar(bar(mm=35, o=100, h=101.2, l=99.5, c=101)) == []
    assert b.positions["AAA"].stop == 100.0
    closed = b.on_bar(bar(mm=40, o=101, h=101.1, l=99.9, c=100.2))
    assert closed[0].exit_reason == "stop" and closed[0].pnl == pytest.approx(0.0)


def test_entry_skipped_when_open_is_already_beyond_stop_or_target():
    b = make()
    b.submit(order())
    assert b.on_bar(bar(o=98.5, h=99, l=98, c=98.6)) == []
    assert not b.positions and not b.pending


def test_flatten_cancels_pending_and_closes_positions_with_slippage():
    b = make(slip=10)
    b.submit(order(symbol="AAA"))
    b.on_bar(bar(symbol="AAA", o=100, h=100.2, l=99.9, c=100))
    b.submit(order(symbol="BBB"))
    closed = b.flatten_all(ts(15, 55), "flatten", {"AAA": 101.0})
    assert len(closed) == 1 and closed[0].exit_reason == "flatten"
    assert closed[0].exit_price == pytest.approx(101.0 * (1 - 0.001))
    assert b.position_count() == 0


def test_commission_reduces_pnl_and_duplicate_exposure_is_rejected():
    b = PaperBroker(BrokerConfig(slippage_bps=0, commission_per_share=0.01, breakeven_at_r=0))
    b.submit(order())
    with pytest.raises(ValueError):
        b.submit(order())
    b.on_bar(bar(o=100, h=100.2, l=99.9, c=100))
    closed = b.on_bar(bar(mm=35, o=100, h=102.5, l=99.9, c=102))
    assert closed[0].fees == pytest.approx(2.0) and closed[0].pnl == pytest.approx(198.0)
    assert b.cash == pytest.approx(100_198.0)
