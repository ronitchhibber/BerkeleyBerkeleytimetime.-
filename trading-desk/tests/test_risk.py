from datetime import timedelta

import pytest

from desk.config import RiskConfig
from desk.models import Trade
from desk.risk import RiskManager

from helpers import DAY, signal, ts


def rm(**overrides) -> RiskManager:
    cfg = RiskConfig(**overrides)
    r = RiskManager(cfg)
    r.start_day(DAY, 100_000.0)
    return r


def check(r, sig=None, **kw):
    args = dict(equity=100_000.0, open_positions=0, open_symbols=set(), avg_dollar_volume=1e9)
    args.update(kw)
    return r.check(sig or signal(), **args)


def closed(pnl, symbol="AAA", reason="stop", at=None) -> Trade:
    at = at or ts(10, 30)
    return Trade(symbol, "long", 10, "orb", at - timedelta(minutes=10), 100, at, 99, reason, pnl, pnl / 100)


def test_sizes_to_risk_budget():
    d = check(rm(max_position_pct=100))
    assert d.approved and d.qty == 500  # 0.5% of 100k = $500 at $1 risk/share
    assert d.risk_dollars == 500


def test_notional_cap_binds_before_risk_budget():
    d = check(rm(), signal(entry=100, stop=99.9, target=100.3))
    assert d.qty == 250  # 25% of 100k / $100


@pytest.mark.parametrize("mult,expected", [(5.0, 500), (1.0, 500), (0.5, 250), (0.1, 50)])
def test_size_multiplier_can_only_shrink(mult, expected):
    assert check(rm(max_position_pct=100), size_multiplier=mult).qty == expected


@pytest.mark.parametrize("mult", [0.0, -1.0])
def test_zero_or_negative_multiplier_rejects(mult):
    assert not check(rm(), size_multiplier=mult).approved


def test_daily_loss_limit_halts_for_the_day():
    r = rm()
    assert not r.check_equity(98_500.0)
    assert r.check_equity(98_000.0) and r.halted
    assert not check(r).approved
    assert "halted" in check(r).reason


def test_trade_cap_open_position_cap_and_duplicate_symbol():
    r = rm(max_trades_per_day=2)
    r.on_order_submitted()
    r.on_order_submitted()
    assert check(r).reason == "daily trade cap reached"
    r = rm()
    assert check(r, open_positions=3).reason == "max open positions reached"
    assert check(r, open_symbols={"AAA"}).reason == "already in or entering this symbol"


def test_time_window():
    r = rm()
    assert not check(r, signal(hh=9, mm=32)).approved
    assert check(r, signal(hh=9, mm=35)).approved
    assert check(r, signal(hh=15, mm=30)).approved
    assert not check(r, signal(hh=15, mm=35)).approved


def test_cooldown_after_stop_out_then_expires():
    r = rm()
    r.on_trade_closed(closed(-100, at=ts(10, 0)))
    assert check(r, signal(hh=10, mm=20)).reason == "symbol in cooldown after a stop-out"
    assert check(r, signal(symbol="BBB", hh=10, mm=20)).approved
    assert check(r, signal(hh=10, mm=30)).approved


def test_consecutive_losses_halt_and_a_win_resets_the_streak():
    r = rm()
    r.on_trade_closed(closed(-100, "A"))
    r.on_trade_closed(closed(-100, "B"))
    r.on_trade_closed(closed(+5, "C", reason="target"))
    r.on_trade_closed(closed(-100, "D"))
    assert not r.halted
    r.on_trade_closed(closed(-100, "E"))
    r.on_trade_closed(closed(-100, "F"))
    assert r.halted and "consecutive" in r.halt_reason


def test_breakeven_scratch_is_not_a_loss_and_does_not_reset_the_streak():
    r = rm()
    r.on_trade_closed(closed(-100, "A"))
    r.on_trade_closed(closed(-100, "B"))
    r.on_trade_closed(closed(-4, "C", at=ts(10, 0)))  # -0.04R: slippage on a breakeven stop
    assert r.consecutive_losses == 2 and not r.halted
    assert check(r, signal(symbol="C", hh=10, mm=5)).approved  # no cooldown either
    r.on_trade_closed(closed(-100, "D"))
    assert r.halted


def test_quality_filters():
    r = rm()
    assert check(r, signal(entry=4, stop=3.9, target=4.3)).reason == "price below minimum"
    assert check(r, avg_dollar_volume=1e6).reason == "average dollar volume below minimum"
    assert "reward:risk" in check(r, signal(target=101.0)).reason
    assert check(r, signal(stop=101.0)).reason == "malformed stop/target"
    assert not check(rm(allow_short=False), signal(side="short", stop=101, target=98)).approved
    assert check(rm(), signal(side="short", stop=101, target=98)).approved


def test_pdt_guard_blocks_fourth_day_trade_under_threshold():
    r = rm(pdt_guard=True)
    for sym in "ABC":
        r.on_trade_closed(closed(+1, sym, reason="target"))
    r.day_start_equity = 20_000.0
    assert "pattern-day-trader" in check(r, equity=20_000.0).reason
    r.day_start_equity = 30_000.0
    assert check(r, equity=30_000.0).approved


def test_kill_switch_file(tmp_path):
    flag = tmp_path / "HALT"
    r = RiskManager(RiskConfig(), kill_switch=flag)
    r.start_day(DAY, 100_000.0)
    assert check(r).approved
    flag.write_text("stop")
    assert r.check_equity(100_000.0)
    assert not check(r).approved and "kill switch" in r.halt_reason


def test_new_day_clears_halt():
    r = rm()
    r.halt("test")
    r.start_day(DAY + timedelta(days=1), 99_000.0)
    assert not r.halted and r.day_start_equity == 99_000.0


def test_pdt_guard_counts_open_positions_and_survives_a_restart(tmp_path):
    state = tmp_path / "risk_state.json"
    r = RiskManager(RiskConfig(pdt_guard=True), state_path=state)
    r.start_day(DAY, 20_000.0)
    r.on_trade_closed(closed(+50, "A", reason="target"))
    r.on_trade_closed(closed(+50, "B", reason="target"))
    # two closed + one open = the third day trade is already committed
    assert "pattern-day-trader" in check(r, equity=20_000.0, open_positions=1).reason
    assert check(r, equity=20_000.0, open_positions=0).approved
    # next session, new process: the history is still there
    fresh = RiskManager(RiskConfig(pdt_guard=True), state_path=state)
    fresh.start_day(DAY + timedelta(days=1), 20_000.0)
    fresh.on_trade_closed(closed(+50, "C", reason="target", at=ts(10, 30, DAY + timedelta(days=1))))
    blocked = check(fresh, signal(day=DAY + timedelta(days=1)), equity=20_000.0)
    assert "pattern-day-trader" in blocked.reason
