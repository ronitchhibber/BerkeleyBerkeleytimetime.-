"""The research loop: plug-in strategies, the experiment gates, and forward-test tracks."""

import json
from datetime import date, datetime, timedelta

import pytest

from desk import experiments
from desk.brief import ANY_SETUP, Brief
from desk.config import Config, StrategyConfig, load_config
from desk.data import generate_bars, trading_days
from desk.experiments import read_jsonl, research_summary, render_research, run_experiment, score_tracks, spec_overrides
from desk.indicators import SymbolState
from desk.models import ET, LONG, SHORT, Bar
from desk.playbook import REGISTRY, LateMomentum, MarketAligned
from desk.strategies import build_strategies
from helpers import signal

SYMBOLS = ["SPY", "AAPL", "NVDA", "TSLA"]


def feed(strategy, bars, tf=5):
    """Run a strategy over bars the way the engine does (all states updated, then strategies)."""
    from itertools import groupby

    states, out = {}, []
    strategy.states = states
    for _, group in groupby(bars, key=lambda b: b.ts):
        group = list(group)
        for b in group:
            st = states.setdefault(b.symbol, SymbolState(b.symbol, tf, 15))
            if st.day != b.ts.date():
                st.start_day(b.ts.date())
            st.update(b)
        for b in group:
            out += strategy.on_bar(states[b.symbol], b)
    return out


@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_every_research_strategy_emits_well_formed_brackets(name):
    bars = generate_bars(SYMBOLS, trading_days(date(2026, 6, 26), 25), seed=3, trend_prob=0.3)
    params = {"pair_revert": {"pairs": [["AAPL", "NVDA"], ["SPY", "TSLA"]]},
              "late_periodicity": {"n": 2}, "overnight_tug": {"n": 2}}.get(name, {})  # four synthetic symbols cannot fill three a side
    signals = feed(REGISTRY[name](StrategyConfig(), params), bars)
    assert signals, f"{name} never fired on 25 synthetic sessions"
    for s in signals:
        assert s.side in (LONG, SHORT) and s.symbol in SYMBOLS
        if s.side == LONG:
            assert s.stop < s.entry < s.target
        else:
            assert s.target < s.entry < s.stop
        assert 9 * 60 + 35 <= s.ts.hour * 60 + s.ts.minute <= 15 * 60 + 30


def test_unknown_names_and_parameters_are_refused():
    with pytest.raises(ValueError, match="unknown parameter"):
        LateMomentum(StrategyConfig(), {"revese": True})
    cfg = StrategyConfig(experimental={"moon_phase": {}})
    with pytest.raises(ValueError, match="unknown experimental strategy"):
        build_strategies(cfg)


def session(symbol, day, closes, open_=None):
    """One session of 78 bars from a list of (bar index -> close) anchor points, flat in between."""
    out, price = [], closes[0] if open_ is None else open_
    t0 = datetime(day.year, day.month, day.day, 9, 30, tzinfo=ET)
    for i in range(78):
        nxt = closes.get(i, price)
        out.append(Bar(symbol, t0 + timedelta(minutes=5 * i), price, max(price, nxt) + 0.05, min(price, nxt) - 0.05, nxt, 1e5))
        price = nxt
    return out


def test_late_momentum_follows_the_morning_and_reverse_fades_it():
    d1, d2 = date(2026, 6, 1), date(2026, 6, 2)
    bars = session("AAA", d1, {0: 100.0}) + session("AAA", d2, {0: 100.0, 3: 101.0})  # up 1% by 10:00
    follow = feed(LateMomentum(StrategyConfig(), {}), bars)
    fade = feed(LateMomentum(StrategyConfig(), {"reverse": True}), bars)
    assert [(s.side, s.ts.hour, s.ts.minute) for s in follow] == [(LONG, 15, 30)]
    assert [(s.side, s.ts.hour, s.ts.minute) for s in fade] == [(SHORT, 15, 30)]
    assert fade[0].stop > fade[0].entry > fade[0].target


def test_market_aligned_drops_signals_against_the_benchmark():
    days = trading_days(date(2026, 6, 26), 12)
    bars = generate_bars(SYMBOLS, days, seed=5, trend_prob=1.0)
    everything = feed(MarketAligned(StrategyConfig(), {"use_ema": False}), bars)
    assert everything
    # Rebuild the benchmark's VWAP side at each signal and check agreement.
    states = {}
    by_ts = {}
    for b in bars:
        by_ts.setdefault(b.ts, []).append(b)
    sides = {}
    for ts in sorted(by_ts):
        for b in by_ts[ts]:
            st = states.setdefault(b.symbol, SymbolState(b.symbol, 5, 15))
            if st.day != b.ts.date():
                st.start_day(b.ts.date())
            st.update(b)
        spy = states["SPY"]
        sides[ts + timedelta(minutes=5)] = LONG if spy.bars[-1].close > spy.vwap else SHORT
    assert all(sides[s.ts] == s.side for s in everything)


def test_only_the_rules_only_brief_allows_research_setups():
    rules = Brief.rules_only("2026-06-01", ["AAA"])
    assert rules.allows(signal("AAA", setup="late_momentum"))[0]
    model = Brief.from_dict({"tickers": [{"symbol": "AAA", "bias": "both", "allowed_setups": [ANY_SETUP, "late_momentum"]}]},
                            day="2026-06-01")
    assert not model.allows(signal("AAA", setup="late_momentum"))[0]
    assert not model.allows(signal("AAA", setup="orb"))[0]  # nothing valid was granted, so the name is avoided


def test_experimental_table_loads_from_toml(tmp_path):
    path = tmp_path / "desk.toml"
    path.write_text('[strategy]\norb_enabled = false\n[strategy.experimental.late_momentum]\nreverse = true\n')
    cfg = load_config(path)
    assert cfg.strategy.experimental == {"late_momentum": {"reverse": True}}
    assert [s.name for s in build_strategies(cfg.strategy)] == ["vwap_pullback", "late_momentum"]


# ---- experiment gates (replay stubbed so the outcomes are exact) -----------------
def stub_bars(n_days=40):
    return generate_bars(["SPY"], trading_days(date(2026, 6, 26), n_days), seed=1)


def stub_replay(design_r, holdout_r, calls):
    def fake(base, variant, bars, *, desk=True):
        calls.append(variant.overrides["risk"].get("max_open_positions"))
        days = sorted({b.ts.date().isoformat() for b in bars})
        tradable = days[base.strategy.warmup_days:]
        out = {d: {"ret": 0.0, "trades": []} for d in days}
        for i, d in enumerate(tradable):
            r = (design_r if d in tradable[:-20] else holdout_r) + (0.3 if i % 2 else -0.3)
            out[d] = {"ret": r * 0.1, "trades": [{"symbol": "SPY", "setup": "x", "side": "long", "r": r, "pnl": r * 100, "exit": "flatten"}] * 2}
        return out
    return fake


def experiment(tmp_path, monkeypatch, design_r, holdout_r, **kw):
    calls = []
    monkeypatch.setattr(experiments, "replay", stub_replay(design_r, holdout_r, calls))
    row = run_experiment(stub_bars(), tmp_path, strategy=kw.pop("strategy", "late_momentum"), hypothesis="test",
                         now=datetime(2026, 6, 26, 17, 0, tzinfo=ET), **kw)
    return row, calls


def test_design_failure_never_reads_the_holdout(tmp_path, monkeypatch):
    row, calls = experiment(tmp_path, monkeypatch, design_r=-0.2, holdout_r=5.0)
    assert row["verdict"].startswith("rejected on design") and row["holdout"] is None and row["track"] is None
    assert calls == [10]  # only the every-signal replay ran; no hard-limits replay, no track
    assert not (tmp_path / "tracks.json").exists() and len(read_jsonl(tmp_path / "experiments.jsonl")) == 1


def test_holdout_failure_is_logged_and_not_promoted(tmp_path, monkeypatch):
    row, _ = experiment(tmp_path, monkeypatch, design_r=0.4, holdout_r=-0.1)
    assert row["verdict"].startswith("failed holdout") and row["holdout"]["avg_r"] < 0 and row["track"] is None


def test_passing_both_gates_registers_a_track_and_repeats_are_not_rerun(tmp_path, monkeypatch):
    row, calls = experiment(tmp_path, monkeypatch, design_r=0.4, holdout_r=0.2, params={"reverse": True})
    assert row["track"] == "late_momentum-E001" and calls == [10, None]
    tracks = json.loads((tmp_path / "tracks.json").read_text())
    assert tracks[0]["overrides"] == spec_overrides("late_momentum", {"reverse": True})
    again, calls2 = experiment(tmp_path, monkeypatch, design_r=-9, holdout_r=-9, params={"reverse": True})
    assert again.get("duplicate") and again["id"] == "E001" and calls2 == []
    other, _ = experiment(tmp_path, monkeypatch, design_r=-1, holdout_r=0, params={"reverse": False})
    assert other["id"] == "E002" and len(read_jsonl(tmp_path / "experiments.jsonl")) == 2
    summary = research_summary(tmp_path)
    assert summary["experiments"] == 2 and summary["holdout_looks"] == 1 and summary["promoted"] == 1
    text = "\n".join(render_research(summary))
    assert "late_momentum-E001" in text and "not looked at" in text


def test_tracks_are_scored_only_on_sessions_after_registration(tmp_path):
    days = trading_days(date(2026, 6, 26), 12)
    bars = generate_bars(SYMBOLS, days, seed=4, trend_prob=1.0)
    registered = datetime(days[-3].year, days[-3].month, days[-3].day, 17, 0, tzinfo=ET)
    experiments.register_track(tmp_path, "E001", "pdh_break", {}, spec_overrides("pdh_break", {}), "test", registered)
    base = Config(symbols=SYMBOLS)
    rows = score_tracks(bars, tmp_path, base=base, now=datetime(2026, 6, 26, 17, 0, tzinfo=ET))
    assert [r["day"] for r in rows] == [days[-2].isoformat(), days[-1].isoformat()]
    assert score_tracks(bars, tmp_path, base=base, now=datetime(2026, 6, 26, 18, 0, tzinfo=ET)) == []
    assert len(read_jsonl(tmp_path / "tracks_ledger.jsonl")) == 2


def test_track_sessions_are_scored_again_once_a_later_session_exists(tmp_path):
    from desk.settle import settle, track_summary

    days = trading_days(date(2026, 6, 26), 12)
    bars = generate_bars(SYMBOLS, days, seed=4, trend_prob=1.0)
    registered = datetime(days[-4].year, days[-4].month, days[-4].day, 17, 0, tzinfo=ET)
    track = experiments.register_track(tmp_path, "E001", "pdh_break", {}, spec_overrides("pdh_break", {}), "test", registered)
    base, now = Config(symbols=SYMBOLS), datetime(2026, 6, 26, 17, 0, tzinfo=ET)
    upto = [b for b in bars if b.ts.date() <= days[-2]]
    recorded = score_tracks(upto, tmp_path, base=base, now=now)
    assert [r["day"] for r in recorded] == [days[-3].isoformat(), days[-2].isoformat()]

    first = settle(upto, tmp_path, {}, base=base, now=now)
    # only the session with a later one after it; the latest may still be revised
    assert [(r["kind"], r["id"], r["day"]) for r in first] == [("track", track, days[-3].isoformat())]
    assert first[0]["return_pct"] == recorded[0]["return_pct"] == first[0]["recorded_return_pct"]  # same bars, same score

    score_tracks(bars, tmp_path, base=base, now=now)
    second = settle(bars, tmp_path, {}, base=base, now=now)
    assert [r["day"] for r in second] == [days[-2].isoformat()]
    assert settle(bars, tmp_path, {}, base=base, now=now) == []
    assert track_summary(tmp_path)[track]["sessions"] == 2 and track_summary(tmp_path)[track]["changed_days"] == 0
    assert len(read_jsonl(tmp_path / "tracks_ledger.jsonl")) == 3  # the rows written on the day are untouched


def test_retired_tracks_stop_being_scored_but_keep_their_rows(tmp_path):
    days = trading_days(date(2026, 6, 26), 12)
    bars = generate_bars(SYMBOLS, days, seed=4, trend_prob=1.0)
    registered = datetime(days[-3].year, days[-3].month, days[-3].day, 17, 0, tzinfo=ET)
    track = experiments.register_track(tmp_path, "E001", "pdh_break", {}, spec_overrides("pdh_break", {}), "test", registered)
    base = Config(symbols=SYMBOLS)
    upto = [b for b in bars if b.ts.date() <= days[-2]]
    assert len(score_tracks(upto, tmp_path, base=base, now=registered)) == 1
    experiments.retire_track(tmp_path, track, "forward record negative", datetime(2026, 6, 25, 18, 0, tzinfo=ET))
    assert score_tracks(bars, tmp_path, base=base, now=registered) == []
    assert len(read_jsonl(tmp_path / "tracks_ledger.jsonl")) == 1
    with pytest.raises(ValueError, match="no track named"):
        experiments.retire_track(tmp_path, "nope", "x", registered)


def test_relative_strength_reverse_shorts_the_leader_and_buys_the_laggard():
    from desk.playbook import RelStrength

    d0, d1 = date(2026, 6, 1), date(2026, 6, 2)
    bars = []
    for sym, late in (("SPY", 100.0), ("UPP", 102.0), ("DWN", 98.0), ("MID", 100.1)):
        bars += session(sym, d0, {0: 100.0}) + session(sym, d1, {0: 100.0, 60: late})
    bars.sort(key=lambda b: (b.ts, b.symbol))
    params = {"at": "15:30", "n": 1, "market_filter": False, "min_excess_pct": 0.5, "basis": "prev_close"}
    follow = {s.symbol: s.side for s in feed(RelStrength(StrategyConfig(), params), bars)}
    fade = {s.symbol: s.side for s in feed(RelStrength(StrategyConfig(), {**params, "reverse": True}), bars)}
    assert follow == {"UPP": LONG, "DWN": SHORT}
    assert fade == {"UPP": SHORT, "DWN": LONG}


def test_open_fade_needs_an_unusually_large_first_bar():
    from desk.playbook import OpenFade

    days = trading_days(date(2026, 6, 12), 8)
    quiet = [b for d in days[:-1] for b in session("AAA", d, {0: 100.1}, open_=100.0)]
    big = session("AAA", days[-1], {0: 101.0}, open_=100.0)   # first bar closes +1%, ten times the usual
    small = session("AAA", days[-1], {0: 100.1}, open_=100.0)
    out = feed(OpenFade(StrategyConfig(), {}), quiet + big)
    assert [(s.side, s.ts.hour, s.ts.minute, s.target) for s in out] == [(SHORT, 9, 35, 100.0)]
    assert feed(OpenFade(StrategyConfig(), {}), quiet + small) == []


def test_daily_reversal_fades_yesterdays_outlier_and_skips_the_benchmark():
    from desk.playbook import DailyReversal

    d = [date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)]
    bars = []
    for sym, day2_close in (("SPY", 100.0), ("UPP", 103.0), ("DWN", 97.0), ("MID", 100.5)):
        bars += session(sym, d[0], {0: 100.0}) + session(sym, d[1], {0: 100.0, 70: day2_close})
        bars += session(sym, d[2], {0: day2_close})
    bars.sort(key=lambda b: (b.ts, b.symbol))
    out = {(s.symbol, s.ts.date()): s.side for s in feed(DailyReversal(StrategyConfig(), {}), bars)}
    assert out == {("UPP", d[2]): SHORT, ("DWN", d[2]): LONG}


def test_narrow_orb_is_a_strict_subset_of_orb_signals():
    from desk.playbook import NarrowOrb
    from desk.strategies import OpeningRangeBreakout

    bars = generate_bars(SYMBOLS, trading_days(date(2026, 6, 26), 25), seed=3, trend_prob=0.3)
    key = lambda s: (s.symbol, s.ts, s.side)  # noqa: E731
    every = {key(s) for s in feed(OpeningRangeBreakout(StrategyConfig()), bars)}
    narrow = {key(s) for s in feed(NarrowOrb(StrategyConfig(), {}), bars)}
    assert narrow and narrow < every


def test_vwap_flip_fires_on_the_first_cross_after_a_one_sided_morning():
    from desk.playbook import VwapFlip

    d0, d1 = date(2026, 6, 1), date(2026, 6, 2)
    # Opens at 100, sits at 99 all morning (below VWAP), then closes at 100.5 at bar 30 (12:05).
    bars = session("AAA", d0, {0: 100.0}) + session("AAA", d1, {0: 99.0, 30: 100.5}, open_=100.0)
    out = feed(VwapFlip(StrategyConfig(), {}), bars)
    assert [(s.side, s.ts.hour, s.ts.minute) for s in out] == [(LONG, 12, 5)]


def test_daily_reversal_can_count_the_overnight_gap():
    from desk.playbook import DailyReversal

    d = [date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)]
    bars = []
    for sym, gap_open in (("SPY", 100.0), ("GAP", 103.0)):  # GAP was flat yesterday, then opens +3%
        bars += session(sym, d[0], {0: 100.0}) + session(sym, d[1], {0: 100.0}) + session(sym, d[2], {0: gap_open})
    bars.sort(key=lambda b: (b.ts, b.symbol))
    assert feed(DailyReversal(StrategyConfig(), {}), bars) == []
    out = feed(DailyReversal(StrategyConfig(), {"include_gap": True}), bars)
    assert [(s.symbol, s.side, s.ts.date()) for s in out] == [("GAP", SHORT, d[2])]


def test_overnight_carry_follows_yesterdays_last_half_hour():
    from desk.playbook import OvernightCarry

    d0, d1 = date(2026, 6, 1), date(2026, 6, 2)
    bars = session("AAA", d0, {0: 100.0, 75: 101.0}) + session("AAA", d1, {0: 101.0})  # late rally of 1%
    follow = feed(OvernightCarry(StrategyConfig(), {}), bars)
    fade = feed(OvernightCarry(StrategyConfig(), {"reverse": True}), bars)
    assert [(s.side, s.ts.date(), s.ts.hour, s.ts.minute) for s in follow] == [(LONG, d1, 9, 35)]
    assert [s.side for s in fade] == [SHORT]


def test_daily_reversal_lookback_measures_over_several_sessions():
    from desk.playbook import DailyReversal

    d = trading_days(date(2026, 6, 12), 8)
    bars = []
    for sym, drift in (("SPY", 0.0), ("RUN", 1.0)):  # RUN gains 1 point a session: +5% over five sessions
        for i, day in enumerate(d):
            bars += session(sym, day, {0: 100.0 + drift * i})
    bars.sort(key=lambda b: (b.ts, b.symbol))
    assert feed(DailyReversal(StrategyConfig(), {"min_move_pct": 4.0}), bars) == []  # one session is only ~1%
    out = feed(DailyReversal(StrategyConfig(), {"min_move_pct": 4.0, "lookback_days": 5, "include_gap": True}), bars)
    assert out and {s.side for s in out} == {SHORT} and min(s.ts.date() for s in out) == d[6]  # needs five full sessions before it


def test_pair_revert_shorts_the_leader_and_buys_the_laggard_once():
    from desk.playbook import PairRevert

    d0, d1 = date(2026, 6, 1), date(2026, 6, 2)
    bars = []
    for sym, noon in (("LEAD", 101.5), ("LAGG", 100.0), ("SOLO", 105.0)):
        bars += session(sym, d0, {0: 100.0}) + session(sym, d1, {0: 100.0, 8: noon})
    bars.sort(key=lambda b: (b.ts, b.symbol))
    out = feed(PairRevert(StrategyConfig(), {"pairs": [["LEAD", "LAGG"]]}), bars)
    assert [(s.symbol, s.side, s.ts.hour, s.ts.minute) for s in out] == [("LAGG", LONG, 10, 30), ("LEAD", SHORT, 10, 30)]


def test_pdh_fail_fades_a_break_that_comes_straight_back_and_leaves_one_that_holds():
    from desk.playbook import PriorDayFail

    d0, d1 = date(2026, 6, 1), date(2026, 6, 2)
    flat = session("AAA", d0, {0: 100.0})                       # yesterday: high 100.05, low 99.95
    failed = session("AAA", d1, {0: 100.0, 5: 100.5, 7: 99.9})  # closes above the high, back inside two bars later
    held = session("AAA", d1, {0: 100.0, 5: 100.5, 20: 99.9})   # stays above for over an hour first
    gapped = session("AAA", d1, {0: 100.5, 3: 99.9}, open_=100.5)  # opened above the high: a gap, not a break
    out = feed(PriorDayFail(StrategyConfig(), {}), flat + failed)
    assert [(s.side, s.ts.hour, s.ts.minute) for s in out] == [(SHORT, 10, 10)]
    assert out[0].stop > out[0].entry and out[0].entry - out[0].target == pytest.approx(2.0 * (out[0].stop - out[0].entry))
    assert feed(PriorDayFail(StrategyConfig(), {}), flat + held) == []
    assert feed(PriorDayFail(StrategyConfig(), {}), flat + gapped) == []
    mirror = session("AAA", d1, {0: 100.0, 5: 99.5, 7: 100.1})
    assert [(s.side, s.ts.hour, s.ts.minute) for s in feed(PriorDayFail(StrategyConfig(), {}), flat + mirror)] == [(LONG, 10, 10)]
    retest = feed(PriorDayFail(StrategyConfig(), {"reverse": True}), flat + failed)
    assert [(s.side, s.ts.hour, s.ts.minute) for s in retest] == [(LONG, 10, 10)]
    assert retest[0].entry - retest[0].stop == pytest.approx(out[0].stop - out[0].entry)   # same distance, other way
    assert retest[0].target - retest[0].entry == pytest.approx(2.0 * (retest[0].entry - retest[0].stop))


def test_inside_break_needs_an_inside_day_first():
    from desk.playbook import InsideBreak

    d = trading_days(date(2026, 6, 1), 3)
    wide = {0: 100.0, 10: 102.0, 20: 98.0, 30: 100.0}
    narrow = {0: 100.0, 10: 101.0, 20: 99.5, 30: 100.0}
    today = {0: 100.0, 12: 101.5}                       # closes above 101.05 at 10:35
    inside = session("AAA", d[0], wide) + session("AAA", d[1], narrow) + session("AAA", d[2], today)
    out = feed(InsideBreak(StrategyConfig(), {}), inside)
    assert [(s.side, s.ts.hour, s.ts.minute) for s in out] == [(LONG, 10, 35)]
    not_inside = session("AAA", d[0], narrow) + session("AAA", d[1], wide) + session("AAA", d[2], {0: 100.0, 12: 102.5})
    assert feed(InsideBreak(StrategyConfig(), {}), not_inside) == []


def test_midday_break_trades_the_first_close_outside_the_lunch_range_once():
    from desk.playbook import MiddayBreak

    d = date(2026, 6, 1)
    out = feed(MiddayBreak(StrategyConfig(), {}), session("AAA", d, {0: 100.0, 30: 100.2, 54: 101.0, 60: 99.0}))
    assert [(s.side, s.ts.hour, s.ts.minute) for s in out] == [(LONG, 14, 5)]   # the later drop is not a second trade
    assert feed(MiddayBreak(StrategyConfig(), {}), session("AAA", d, {0: 100.0, 30: 100.2, 70: 101.0})) == []  # after 15:00
    assert feed(MiddayBreak(StrategyConfig(), {}), session("AAA", d, {0: 100.0, 20: 101.0})) == []  # moved before lunch only


# ---- setups taken from the Bear Bull Traders course material ---------------------------
def course(name, bars, **params):
    """Signals from one course setup, with the stock-in-play filter off unless asked for."""
    out = feed(REGISTRY[name](StrategyConfig(), {"min_rvol": 0, **params}), bars)
    return [(s.side, s.ts.hour, s.ts.minute) for s in out]


COURSE_DAYS = trading_days(date(2026, 6, 1), 3)


def one(closes, day=0, **kw):
    return session("AAA", COURSE_DAYS[day], closes, **kw)


def test_abcd_needs_a_leg_a_40_to_70_percent_pullback_and_a_break_of_b():
    assert course("abcd", one({0: 100, 6: 102, 8: 101, 12: 102.3})) == [(LONG, 10, 35)]
    assert course("abcd", one({0: 100, 6: 102, 8: 101.8, 12: 102.3})) == []      # pullback too shallow
    assert course("abcd", one({0: 100, 6: 98, 8: 99, 12: 97.7})) == [(SHORT, 10, 35)]   # reverse ABCD


def test_orb5_uses_the_first_candles_body_and_skips_a_wild_open():
    prior = one({0: 100, 10: 101, 20: 100})
    assert course("orb5_vwap", prior + one({0: 100.05, 3: 100.6}, day=1, open_=100.0)) == [(LONG, 9, 50)]
    assert course("orb5_vwap", prior + one({0: 100.05, 3: 99.4}, day=1, open_=100.0)) == [(SHORT, 9, 50)]
    assert course("orb5_vwap", prior + one({0: 101.5, 3: 102.5}, day=1, open_=100.0)) == []  # first candle wider than the daily ATR
    out = feed(REGISTRY["orb5_vwap"](StrategyConfig(), {"min_rvol": 0}), prior + one({0: 100.05, 3: 100.6}, day=1, open_=100.0))
    assert out[0].stop < 100.3 < out[0].entry    # the stop sits at VWAP, not at the range


def test_parabolic_reversal_fades_only_a_stretched_move_back_to_the_ema():
    out = feed(REGISTRY["parabolic_reversal"](StrategyConfig(), {"min_rvol": 0}), one({0: 100, 10: 102, 11: 101.6}))
    assert [(s.side, s.ts.hour, s.ts.minute) for s in out] == [(SHORT, 10, 30)]
    assert 100.0 < out[0].target < out[0].entry < 102.0 < out[0].stop
    assert course("parabolic_reversal", one({0: 100, 10: 100.3, 11: 100.2})) == []   # not stretched


def test_lightning_bolt_needs_the_shallow_pullback_and_the_second_candle():
    path = {0: 100, 1: 98, 5: 98.6, 8: 99.5, 9: 98.5, 10: 99.3, 11: 99.5}
    assert course("lightning_bolt", one(path), min_trend_atr=1.0) == [(LONG, 10, 30)]
    assert course("lightning_bolt", one({**path, 9: 98.2}), min_trend_atr=1.0) == []    # pulled back too far through VWAP
    assert course("lightning_bolt", one({**path, 11: 99.2}), min_trend_atr=1.0) == []   # no second candle in the same direction
    mirror = {0: 100, 1: 102, 5: 101.4, 8: 100.5, 9: 101.5, 10: 100.7, 11: 100.5}
    assert course("lightning_bolt", one(mirror), min_trend_atr=1.0) == [(SHORT, 10, 30)]


def test_mountain_pass_shorts_a_failed_second_top_toward_vwap():
    out = feed(REGISTRY["mountain_pass"](StrategyConfig(), {"min_rvol": 0}),
               one({0: 100, 6: 102, 8: 101, 12: 101.9, 13: 101.6, 14: 101.1}))
    assert [(s.side, s.ts.hour, s.ts.minute) for s in out] == [(SHORT, 10, 45)]
    assert out[0].stop > 102.05 and out[0].target < out[0].entry
    assert course("mountain_pass", one({0: 100, 6: 102, 8: 101, 12: 102.4, 13: 102.1, 14: 101.8})) == []  # made a new high


def test_vwap_false_break_fades_a_cross_that_fails_quickly_only():
    assert course("vwap_false_break", one({0: 100, 1: 99.5, 12: 99.9, 13: 99.3})) == [(SHORT, 10, 40)]
    assert course("vwap_false_break", one({0: 100, 1: 99.5, 12: 99.9, 17: 99.3})) == []   # held above for five bars: a trend


def test_vwap_reversal_waits_for_the_new_lows_to_stop():
    out = feed(REGISTRY["vwap_reversal"](StrategyConfig(), {"min_rvol": 0}), one({0: 100, 3: 98, 4: 98.2, 5: 98.4, 6: 98.7}))
    assert [(s.side, s.ts.hour, s.ts.minute) for s in out] == [(LONG, 10, 5)]
    assert out[0].stop < 97.95 < out[0].entry < out[0].target < 100.0     # stop under the low of the day, target VWAP
    assert course("vwap_reversal", one({0: 100, 3: 98, 4: 97.8, 5: 97.6, 6: 97.9})) == []   # still making new lows


def test_red_to_green_trades_the_first_cross_of_yesterdays_close():
    y = one({0: 100})
    assert course("red_to_green", y + one({0: 99.5, 4: 100.3}, day=1, open_=99.5)) == [(LONG, 9, 55)]
    assert course("red_to_green", y + one({0: 100.5, 4: 100.8}, day=1, open_=100.5)) == []      # opened green and stayed green
    assert course("red_to_green", y + one({0: 100.5, 4: 99.7}, day=1, open_=100.5)) == [(SHORT, 9, 55)]


def test_course_setups_stand_aside_when_the_stock_is_not_in_play():
    bars = one({0: 100, 6: 102, 8: 101, 12: 102.3})
    assert feed(REGISTRY["abcd"](StrategyConfig(), {}), bars) == []   # no volume history yet, so not known to be in play


def late_days(n=7):
    """AAA rallies 1% in the last half hour every session, BBB falls 1%, the rest are flat."""
    days, bars = trading_days(date(2026, 6, 1), n), []
    for day in days:
        bars += session("AAA", day, {0: 100.0, 75: 101.0}) + session("BBB", day, {0: 100.0, 75: 99.0})
        bars += session("CCC", day, {0: 100.0}) + session("DDD", day, {0: 100.0})
    bars.sort(key=lambda b: (b.ts, b.symbol))
    return days, bars


def test_late_periodicity_buys_the_habitual_late_riser_and_shorts_the_late_faller():
    from desk.playbook import LatePeriodicity

    days, bars = late_days()
    out = feed(LatePeriodicity(StrategyConfig(), {"n": 1}), bars)
    assert {(s.symbol, s.side) for s in out} == {("AAA", LONG), ("BBB", SHORT)}
    assert {(s.ts.hour, s.ts.minute) for s in out} == {(15, 30)}
    assert min(s.ts.date() for s in out) == days[5]  # needs five full sessions of history first
    long = next(s for s in out if s.side == LONG)
    assert long.stop < long.entry < long.target and round((long.target - long.entry) / (long.entry - long.stop), 6) == 3.0


def test_late_periodicity_stands_aside_without_a_spread_or_enough_names():
    from desk.playbook import LatePeriodicity

    days, bars = late_days()
    assert feed(LatePeriodicity(StrategyConfig(), {"n": 1, "min_excess_pct": 2.0}), bars) == []  # nobody is 2% from the pack
    assert feed(LatePeriodicity(StrategyConfig(), {"n": 3}), bars) == []  # four names cannot fill three a side
    flat = [b for b in bars if b.symbol in ("CCC", "DDD")]
    assert feed(LatePeriodicity(StrategyConfig(), {"n": 1}), flat) == []


def test_late_periodicity_ignores_shortened_sessions():
    from desk.playbook import LatePeriodicity

    days, bars = late_days(8)
    half_day = datetime(days[2].year, days[2].month, days[2].day, 13, 0, tzinfo=ET)
    cut = [b for b in bars if not (b.ts.date() == days[2] and b.ts >= half_day)]
    out = feed(LatePeriodicity(StrategyConfig(), {"n": 1}), cut)
    assert out and min(s.ts.date() for s in out) == days[6]  # the half day does not count as history


def market_days(spy_close):
    """Three sessions: flat, then SPY closes at `spy_close` while AAA does its own thing, then flat."""
    d = [date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)]
    bars = []
    for sym, close in (("SPY", spy_close), ("AAA", 103.0), ("BBB", 100.0)):
        bars += session(sym, d[0], {0: 100.0}) + session(sym, d[1], {0: 100.0, 70: close}) + session(sym, d[2], {0: close})
    bars.sort(key=lambda b: (b.ts, b.symbol))
    return d, bars


def test_market_reversal_fades_a_large_index_day_in_every_name():
    from desk.playbook import MarketReversal

    d, bars = market_days(99.0)  # SPY fell 1% yesterday
    out = feed(MarketReversal(StrategyConfig(), {}), bars)
    assert {(s.symbol, s.side, s.ts.date(), s.ts.hour, s.ts.minute) for s in out} == {
        (sym, LONG, d[2], 9, 35) for sym in ("SPY", "AAA", "BBB")}  # AAA's own +3% does not matter
    assert all(s.stop < s.entry < s.target for s in out)
    d, bars = market_days(101.0)
    assert {s.side for s in feed(MarketReversal(StrategyConfig(), {}), bars)} == {SHORT}


def test_market_reversal_stands_aside_after_a_quiet_index_day():
    from desk.playbook import MarketReversal

    d, bars = market_days(100.5)  # +0.5% is under the 0.75% threshold
    assert feed(MarketReversal(StrategyConfig(), {}), bars) == []
    assert {s.side for s in feed(MarketReversal(StrategyConfig(), {"min_move_pct": 0.4}), bars)} == {SHORT}
    no_bench = [b for b in market_days(99.0)[1] if b.symbol != "SPY"]
    assert feed(MarketReversal(StrategyConfig(), {}), no_bench) == []


def test_range_close_fades_where_yesterday_closed_in_its_range():
    from desk.playbook import RangeClose

    d = trading_days(date(2026, 6, 1), 4)
    bars = []
    # day 3: LOW sells off and closes on its low, TOP rallies and closes on its high, MID round-trips to the middle
    for sym, path in (("LOW", {0: 100.0, 77: 97.0}), ("TOP", {0: 100.0, 77: 103.0}), ("MID", {0: 100.0, 30: 103.0, 77: 101.5})):
        bars += session(sym, d[0], {0: 100.0, 40: 102.0, 77: 100.0}) + session(sym, d[1], {0: 100.0, 40: 102.0, 77: 101.0})
        bars += session(sym, d[2], path) + session(sym, d[3], {0: path[77]})
    bars.sort(key=lambda b: (b.ts, b.symbol))
    out = [s for s in feed(RangeClose(StrategyConfig(), {}), bars) if s.ts.date() == d[3]]
    assert {(s.symbol, s.side, s.ts.hour, s.ts.minute) for s in out} == {("LOW", LONG, 9, 35), ("TOP", SHORT, 9, 35)}
    assert all((s.stop < s.entry < s.target) == (s.side == LONG) for s in out)


def test_range_close_ignores_a_tiny_range():
    from desk.playbook import RangeClose

    d = trading_days(date(2026, 6, 1), 4)
    bars = session("AAA", d[0], {0: 100.0, 40: 103.0, 77: 101.0}) + session("AAA", d[1], {0: 100.0, 40: 103.0, 77: 101.0})
    bars += session("AAA", d[2], {0: 100.0}) + session("AAA", d[3], {0: 100.0})  # day 3 barely moves
    assert [s for s in feed(RangeClose(StrategyConfig(), {}), bars) if s.ts.date() == d[3]] == []


def volume_days(mult):
    """Twelve quiet sessions, then one with `mult` times the volume, then the session being traded."""
    d = trading_days(date(2026, 6, 1), 14)
    bars = []
    for i, day in enumerate(d):
        for b in session("AAA", day, {0: 100.0, 40: 101.0, 77: 100.0}):
            bars.append(Bar(b.symbol, b.ts, b.open, b.high, b.low, b.close, b.volume * (mult if i == 12 else 1.0)))
    return d, bars


def test_volume_shock_buys_the_session_after_unusual_volume():
    from desk.playbook import VolumeShock

    d, bars = volume_days(2.0)
    out = feed(VolumeShock(StrategyConfig(), {}), bars)
    assert [(s.side, s.ts.date(), s.ts.hour, s.ts.minute) for s in out] == [(LONG, d[13], 9, 35)]
    assert out[0].stop < out[0].entry < out[0].target


def test_volume_shock_needs_a_real_spike_and_enough_history():
    from desk.playbook import VolumeShock

    d, bars = volume_days(1.2)
    assert feed(VolumeShock(StrategyConfig(), {}), bars) == []
    d, bars = volume_days(2.0)
    assert feed(VolumeShock(StrategyConfig(), {"min_days": 13}), bars) == []  # only twelve sessions before the spike


def gap_day(open_, third_close):
    """A flat session at 100, then one that opens at `open_` and closes its third bar at `third_close`."""
    d0, d1 = date(2026, 6, 1), date(2026, 6, 2)
    mid = (open_ + third_close) / 2.0
    return d1, session("AAA", d0, {0: 100.0}) + session("AAA", d1, {0: mid, 2: third_close}, open_=open_)


def test_gap_go_trades_with_a_gap_that_holds_beyond_its_open():
    from desk.playbook import GapGo

    d1, bars = gap_day(101.0, 101.6)  # gapped up 1% and still rising after 15 minutes
    out = feed(GapGo(StrategyConfig(), {}), bars)
    assert [(s.side, s.ts.date(), s.ts.hour, s.ts.minute) for s in out] == [(LONG, d1, 9, 45)]
    assert out[0].stop < out[0].entry < out[0].target
    assert round((out[0].target - out[0].entry) / (out[0].entry - out[0].stop), 6) == 2.0
    d1, bars = gap_day(99.0, 98.4)
    out = feed(GapGo(StrategyConfig(), {}), bars)
    assert [s.side for s in out] == [SHORT] and out[0].stop > out[0].entry > out[0].target


def test_gap_go_leaves_failing_and_small_gaps_alone():
    from desk.playbook import GapFade, GapGo

    d1, failing = gap_day(101.0, 100.6)  # gapped up, now below its open: gap_fade's trade, not this one
    assert feed(GapGo(StrategyConfig(), {}), failing) == []
    assert [s.side for s in feed(GapFade(StrategyConfig(), {}), failing)] == [SHORT]
    d1, small = gap_day(100.3, 100.9)
    assert feed(GapGo(StrategyConfig(), {}), small) == []


def ema_day(path):
    d0, d1 = date(2026, 6, 1), date(2026, 6, 2)
    return session("AAA", d0, {0: 100.0}) + session("AAA", d1, path)


def test_ema_cross_trades_the_crossover_once_per_side():
    from desk.playbook import EmaCross

    # dips so the fast average sits under the slow one, rallies through it, then does the same the other way twice
    out = feed(EmaCross(StrategyConfig(), {}), ema_day({0: 100.0, 10: 99.0, 30: 101.0, 45: 98.0, 60: 102.0}))
    assert [(s.side, s.ts.hour, s.ts.minute) for s in out] == [(LONG, 12, 5), (SHORT, 13, 25)]  # the second long is skipped
    long, short = out
    assert long.stop < long.entry < long.target and short.stop > short.entry > short.target
    assert round((long.target - long.entry) / (long.entry - long.stop), 6) == 2.0


def test_ema_cross_waits_for_enough_bars_and_respects_vwap():
    from desk.playbook import EmaCross

    early = ema_day({0: 100.0, 3: 99.0, 10: 101.0})  # the cross comes 11 bars in, before the slow average means anything
    assert feed(EmaCross(StrategyConfig(), {}), early) == []
    under = ema_day({0: 100.0, 5: 90.0, 40: 90.5})  # a cross up far below the session's VWAP
    assert feed(EmaCross(StrategyConfig(), {}), under) == []
    assert [s.side for s in feed(EmaCross(StrategyConfig(), {"vwap_filter": False}), under)] == [LONG]


def test_noise_band_can_be_limited_to_named_symbols():
    from desk.playbook import NoiseBand

    bars = generate_bars(SYMBOLS, trading_days(date(2026, 6, 26), 25), seed=3, trend_prob=0.3)
    key = lambda s: (s.symbol, s.ts, s.side)  # noqa: E731
    every = {key(s) for s in feed(NoiseBand(StrategyConfig(), {}), bars)}
    index_only = {key(s) for s in feed(NoiseBand(StrategyConfig(), {"symbols": ["SPY"]}), bars)}
    assert index_only and index_only == {k for k in every if k[0] == "SPY"}


def orb_day(path):
    d0, d1 = date(2026, 6, 1), date(2026, 6, 2)
    return d1, session("AAA", d0, {0: 100.0}) + session("AAA", d1, path)


def test_orb_retest_trades_the_break_when_it_dips_back_inside():
    from desk.playbook import OrbFade, OrbRetest

    # opening range tops out near 100.55; closes above it at bar 5, back inside at bar 8
    d1, bars = orb_day({0: 100.0, 2: 100.5, 5: 101.0, 8: 100.3})
    out = feed(OrbRetest(StrategyConfig(), {}), bars)
    assert [(s.side, s.ts.date(), s.ts.hour, s.ts.minute) for s in out] == [(LONG, d1, 10, 15)]
    assert out[0].stop < out[0].entry < out[0].target
    assert round((out[0].target - out[0].entry) / (out[0].entry - out[0].stop), 6) == 2.0
    fade = feed(OrbFade(StrategyConfig(), {"min_rr": 0.0}), bars)  # the same bar, read the other way
    assert [(s.side, s.ts) for s in fade] == [(SHORT, out[0].ts)]
    d1, bars = orb_day({0: 100.0, 2: 99.5, 5: 99.0, 8: 99.7})
    out = feed(OrbRetest(StrategyConfig(), {}), bars)
    assert [s.side for s in out] == [SHORT] and out[0].stop > out[0].entry > out[0].target


def test_orb_retest_skips_breaks_that_hold_or_come_back_too_late():
    from desk.playbook import OrbRetest

    d1, held = orb_day({0: 100.0, 2: 100.5, 5: 101.0})
    assert feed(OrbRetest(StrategyConfig(), {}), held) == []
    d1, slow = orb_day({0: 100.0, 2: 100.5, 5: 101.0, 20: 100.3})  # back inside 15 bars later
    assert feed(OrbRetest(StrategyConfig(), {}), slow) == []
    d1, late = orb_day({0: 100.0, 2: 100.5, 40: 101.0, 43: 100.3})  # the whole thing happens after noon
    assert feed(OrbRetest(StrategyConfig(), {}), late) == []


def tug_days(n=9):
    """AAA opens 1% up every session and gives it back by the close, BBB the reverse, the rest are flat."""
    days, bars = trading_days(date(2026, 6, 1), n), []
    for day in days:
        bars += session("AAA", day, {0: 101.0, 40: 100.0}) + session("BBB", day, {0: 99.0, 40: 100.0})
        bars += session("CCC", day, {0: 100.0}) + session("DDD", day, {0: 100.0})
    bars.sort(key=lambda b: (b.ts, b.symbol))
    return days, bars


def test_overnight_tug_shorts_the_habitual_overnight_riser_and_buys_the_faller():
    from desk.playbook import OvernightTug

    days, bars = tug_days()
    out = feed(OvernightTug(StrategyConfig(), {"n": 1}), bars)
    assert {(s.symbol, s.side) for s in out} == {("AAA", SHORT), ("BBB", LONG)}
    assert {(s.ts.hour, s.ts.minute) for s in out} == {(9, 35)}
    assert min(s.ts.date() for s in out) == days[6]  # six prior sessions give the five nights it needs
    short = next(s for s in out if s.side == SHORT)
    assert short.target < short.entry < short.stop
    assert round((short.entry - short.target) / (short.stop - short.entry), 6) == 3.0


def test_overnight_tug_stands_aside_without_a_spread_or_enough_names():
    from desk.playbook import OvernightTug

    days, bars = tug_days()
    assert feed(OvernightTug(StrategyConfig(), {"n": 1, "min_excess_pct": 2.0}), bars) == []  # nobody is 2% a night from the pack
    assert feed(OvernightTug(StrategyConfig(), {"n": 3}), bars) == []  # four names cannot fill three a side
    flat = [b for b in bars if b.symbol in ("CCC", "DDD")]
    assert feed(OvernightTug(StrategyConfig(), {"n": 1}), flat) == []
