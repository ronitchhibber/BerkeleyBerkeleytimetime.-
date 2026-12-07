from collections import Counter
from datetime import date, time

import pytest

from desk.brief import Brief, TickerCall
from desk.broker.paper import PaperBroker
from desk.config import Config, DeskConfig
from desk.data import generate_bars, synthetic_news, trading_days
from desk.engine import Engine
from desk.llm.mock import MockLLM
from desk.research import ResearchDesk

SYMBOLS = ["SPY", "AAPL", "NVDA", "TSLA"]
END = date(2026, 6, 26)


def make_engine(cfg=None, desk=True, **engine_kw):
    cfg = cfg or Config(symbols=SYMBOLS)
    research = ResearchDesk(MockLLM(), cfg.desk, cfg.risk) if desk else None
    return Engine(cfg, PaperBroker(cfg.broker, cfg.strategy.timeframe_minutes), desk=research, news_fn=synthetic_news, **engine_kw)


def bars(days=30, seed=3, **kw):
    return generate_bars(SYMBOLS, trading_days(END, days), seed=seed, **kw)


@pytest.fixture(scope="module")
def run():
    engine = make_engine()
    stats = engine.run(bars())
    return engine, stats


def test_backtest_trades_and_is_deterministic(run):
    engine, stats = run
    assert stats["trades"] > 20
    again = make_engine()
    assert again.run(bars()) == stats


def test_nothing_is_held_overnight_and_exits_respect_the_clock(run):
    engine, _ = run
    for t in engine.journal.trades:
        assert t.entry_ts.date() == t.exit_ts.date()
        assert t.entry_ts.time() >= time(9, 35)
        assert t.entry_ts.time() <= time(15, 30)
        assert t.exit_ts.time() <= time(15, 55)
    assert engine.broker.position_count() == 0


def test_daily_caps_hold(run):
    engine, _ = run
    cfg = engine.cfg.risk
    per_day = Counter(t.entry_ts.date() for t in engine.journal.trades)
    assert max(per_day.values()) <= cfg.max_trades_per_day
    orders = [d for d in engine.journal.decisions if d["approved"]]
    assert all(d["risk_dollars"] <= 100_000 * 1.05 * cfg.risk_per_trade_pct / 100 for d in orders)
    assert all(0 < d["size_multiplier"] <= 1 for d in orders)


def test_warmup_sessions_do_not_trade(run):
    engine, _ = run
    first_days = trading_days(END, 30)[: engine.cfg.strategy.warmup_days]
    assert not [t for t in engine.journal.trades if t.entry_ts.date() in first_days]
    assert [d.brief_source for d in engine.days[:5]] == ["stand-down"] * 5


def test_every_signal_gets_a_logged_decision(run):
    engine, _ = run
    stages = Counter(d["stage"] for d in engine.journal.decisions)
    assert stages["order"] == len([d for d in engine.journal.decisions if d["approved"]])
    assert set(stages) <= {"brief", "risk", "gate", "order", "broker"}
    assert engine.journal.rejections()


def test_daily_loss_limit_stops_the_day():
    cfg = Config(symbols=SYMBOLS)
    cfg.risk.max_daily_loss_pct = 0.3
    cfg.risk.max_consecutive_losses = 99
    engine = make_engine(cfg, desk=False)
    engine.run(bars(days=40, seed=5, reversion=0.03))  # chop: breakouts fail
    halted = [d for d in engine.days if d.halted and "daily loss" in d.halted]
    assert halted, "expected at least one daily-loss halt"
    equity = dict(engine.journal.daily_equity)
    prev = cfg.broker.starting_cash
    for d in engine.days:
        day_loss_pct = (prev - equity[d.day]) / prev * 100
        assert day_loss_pct < cfg.risk.max_daily_loss_pct + 0.6  # limit plus one bar of overshoot
        prev = equity[d.day]
    for d in halted:
        last_entry = max(t.entry_ts for t in engine.journal.trades if t.entry_ts.date().isoformat() == d.day)
        halts = [t.exit_ts for t in engine.journal.trades if t.exit_ts.date().isoformat() == d.day and t.exit_reason == "halt"]
        assert not halts or last_entry <= max(halts)


def test_brief_override_restricts_what_trades():
    day_bars = bars(days=12, seed=9, trend_prob=1.0)
    last_day = day_bars[-1].ts.date().isoformat()
    brief = Brief(day=last_day, tickers={"NVDA": TickerCall("NVDA", bias="long", size_multiplier=0.5)}, source="import")
    engine = make_engine(desk=False, brief_override=brief)
    engine.run(day_bars)
    assert engine.journal.trades
    assert {t.symbol for t in engine.journal.trades} == {"NVDA"}
    assert {t.side for t in engine.journal.trades} == {"long"}
    assert all(d["size_multiplier"] <= 0.5 for d in engine.journal.decisions if d["approved"])


def test_no_trade_day_brief_blocks_everything():
    engine = make_engine(desk=False, brief_override=Brief.stand_down("x", "test"))
    engine.run(bars(days=10))
    assert engine.journal.trades == []
    assert {d["reason"] for d in engine.journal.decisions} <= {"desk called a no-trade day"}


def test_kill_switch_halts_and_flattens(tmp_path):
    from desk.risk import RiskManager

    cfg = Config(symbols=SYMBOLS)
    flag = tmp_path / "HALT"
    engine = make_engine(cfg, desk=False, risk=RiskManager(cfg.risk, kill_switch=flag))
    data = bars(days=8, seed=4, trend_prob=1.0)
    days = sorted({b.ts.date() for b in data})
    engine.run([b for b in data if b.ts.date() < days[-1]])
    before = len(engine.journal.trades)
    flag.write_text("stop")
    engine.run([b for b in data if b.ts.date() == days[-1]])
    assert len(engine.journal.trades) == before
    assert engine.days[-1].halted == "kill switch file present"


def test_premarket_brief_uses_indicative_prices():
    engine = make_engine()
    data = bars(days=8)
    engine.warm(data)
    prices = {s: engine.states[s].prev_close * (1.05 if s == "NVDA" else 1.0) for s in SYMBOLS}
    brief = engine.premarket_brief(date(2026, 6, 29), prices)
    assert brief.source == "desk:mock" and "NVDA" in brief.tickers
    rows = {r["symbol"]: r for r in engine.universe_context(prices)}
    assert rows["NVDA"]["gap_pct"] == pytest.approx(5.0)


def test_random_walk_has_no_edge_after_costs():
    """Sanity check against look-ahead: on pure noise the bot must not make money."""
    cfg = Config(symbols=SYMBOLS)
    cfg.risk.max_trades_per_day = 40
    cfg.risk.max_open_positions = 4
    cfg.risk.max_consecutive_losses = 99
    cfg.risk.max_daily_loss_pct = 10
    rs = []
    for seed in (1, 2, 3):
        engine = make_engine(cfg, desk=False)
        engine.run(generate_bars(SYMBOLS, trading_days(END, 120), seed=seed, catalyst_prob=0))
        rs += [t.r_multiple for t in engine.journal.trades]
    assert len(rs) > 1500
    assert -0.15 < sum(rs) / len(rs) < 0.05
