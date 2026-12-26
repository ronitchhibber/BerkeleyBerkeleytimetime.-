import json
from datetime import date, datetime, timedelta

import pytest

from desk.config import Config
from desk.data import generate_bars, trading_days
from desk.data.yahoo import complete_sessions, fetch_bars, parse_chart
from desk.lab import BASELINE, FLAT, Variant, _pre_committed, build_grid, compound, run_lab, select, t_stat, walk_forward
from desk.models import ET

SYMBOLS = ["SPY", "AAPL", "NVDA"]


# ---- Yahoo feed ----------------------------------------------------------------
def epoch(day, hh, mm, ss=0):
    return int(datetime(day.year, day.month, day.day, hh, mm, ss, tzinfo=ET).timestamp())


def chart(stamps, rows):
    cols = list(zip(*rows))
    quote = dict(zip(("open", "high", "low", "close", "volume"), (list(c) for c in cols)))
    return {"chart": {"result": [{"timestamp": stamps, "indicators": {"quote": [quote]}}], "error": None}}


def test_yahoo_parse_keeps_only_closed_regular_session_bars():
    d = date(2026, 12, 4)
    good = (100.0, 101.0, 99.5, 100.5, 5000)
    payload = chart(
        [epoch(d, 9, 25), epoch(d, 9, 30), epoch(d, 9, 35), epoch(d, 9, 40), epoch(d, 9, 45), epoch(d, 9, 47, 18)],
        [good, good, (None, None, None, None, None), good, good, good],
    )
    now = datetime(2026, 12, 4, 9, 47, 30, tzinfo=ET)
    bars = parse_chart("SPY", payload, 5, now)
    # dropped: pre-market 9:25, the null row, the 9:45 bar still forming, the live quote stamp
    assert [(b.ts.hour, b.ts.minute) for b in bars] == [(9, 30), (9, 40)]
    assert bars[0].ts.tzinfo is not None and bars[0].symbol == "SPY" and bars[0].volume == 5000.0


def test_yahoo_parse_raises_on_an_error_payload():
    with pytest.raises(ValueError, match="Yahoo error"):
        parse_chart("NOPE", {"chart": {"result": None, "error": {"code": "Not Found"}}}, 5, datetime.now(ET))


def test_yahoo_fetch_falls_back_to_the_second_host_and_sends_no_personal_details():
    d = date(2026, 12, 4)
    body = json.dumps(chart([epoch(d, 9, 30)], [(1.0, 2.0, 0.5, 1.5, 10)])).encode()
    calls = []

    def transport(method, url, headers, data, timeout):
        calls.append((url, headers))
        return (404, b"{}") if "query1" in url else (200, body)

    bars = fetch_bars(["SPY"], transport=transport, now_fn=lambda: datetime(2026, 12, 5, 10, 0, tzinfo=ET))
    assert len(bars) == 1 and "query2" in calls[-1][0] and "interval=5m" in calls[-1][0]
    assert all("@" not in str(h) for _, h in calls)


def test_session_in_progress_is_dropped():
    bars = generate_bars(SYMBOLS, trading_days(date(2026, 6, 26), 3), seed=1)
    mid_session = datetime(2026, 6, 26, 11, 0, tzinfo=ET)
    kept = {b.ts.date() for b in complete_sessions(bars, now=mid_session)}
    assert date(2026, 6, 26) not in kept and len(kept) == 2
    after_close = datetime(2026, 6, 26, 16, 30, tzinfo=ET)
    assert len({b.ts.date() for b in complete_sessions(bars, now=after_close)}) == 3


# ---- selection -----------------------------------------------------------------
def fake(returns_by_variant):
    days = [f"2026-01-{i + 1:02d}" for i in range(len(next(iter(returns_by_variant.values()))))]
    return days, {v: {d: {"ret": r, "trades": []} for d, r in zip(days, rets)} for v, rets in returns_by_variant.items()}


def test_grid_is_small_unique_and_contains_the_defaults():
    grid = build_grid()
    ids = [v.id for v in grid]
    assert len(ids) == len(set(ids)) == 45 and BASELINE in ids
    base = next(v for v in grid if v.id == BASELINE)
    assert base.overrides["strategy"]["orb_r_multiple"] == Config().strategy.orb_r_multiple
    assert base.overrides["strategy"]["orb_minutes"] == Config().strategy.orb_minutes


def test_select_keeps_the_incumbent_unless_clearly_beaten_and_stands_aside_when_nothing_works():
    days, results = fake({"a": [0.3, 0.1, 0.2, 0.25], "b": [0.3, 0.101, 0.2, 0.25], "c": [-0.2, -0.1, -0.3, -0.2]})
    assert select(results, days)[0] == "b"
    assert select(results, days, incumbent="a")[0] == "a"  # b is better by a hair: not worth switching
    assert select(results, days, incumbent="c")[0] == "b"  # c is clearly worse
    _, losers = fake({"x": [-0.2, -0.1, -0.3, -0.2], "y": [-0.5, -0.1, -0.2, -0.4]})
    assert select(losers, days)[0] == FLAT


def test_walk_forward_never_looks_at_the_day_it_scores_or_later():
    a = [0.2, 0.3, 0.1, 0.25, 0.2, 0.3, -0.5, -0.4, -0.6, -0.5]
    b = [-0.2, -0.1, -0.3, -0.2, -0.1, -0.2, 0.5, 0.6, 0.4, 0.5]
    days, results = fake({"a": a, "b": b})
    picks = walk_forward(results, days, train=4)
    # change everything from day 7 on: choices for days 5-7 must not move
    days2, results2 = fake({"a": a[:6] + [9.0] * 4, "b": b[:6] + [-9.0] * 4})
    picks2 = walk_forward(results2, days2, train=4)
    assert [p["variant"] for p in picks[:3]] == [p["variant"] for p in picks2[:3]] == ["a", "a", "a"]
    assert picks[0]["day"] == days[4]


def test_stats_helpers():
    assert t_stat([1.0, 1.0, 1.0]) == 0.0 and t_stat([0.1, 0.2]) == 0.0
    assert t_stat([0.1, 0.2, 0.3]) > 0 > t_stat([-0.1, -0.2, -0.3])
    assert compound([10.0, -10.0]) == pytest.approx(-1.0)


def test_pre_commitment_requires_the_lock_to_predate_the_open():
    champ = {"variant": "a", "locked_after": "2026-12-04", "locked_at": "2026-12-04T17:00:00-05:00"}
    assert _pre_committed(champ, "2026-12-04", "2026-12-07")
    assert not _pre_committed(champ, "2026-12-07", "2026-12-08")  # a session was skipped
    late = dict(champ, locked_at="2026-12-07T14:03:00-05:00")  # written while Monday was already trading
    assert not _pre_committed(late, "2026-12-04", "2026-12-07")
    assert not _pre_committed(None, "2026-12-04", "2026-12-07")


# ---- the daily run -------------------------------------------------------------
GRID = [
    Variant(BASELINE, "defaults", {}),
    Variant("vwap-both-2R", "vwap only", {"strategy": {"orb_enabled": False}}),
    Variant("orb-long-3R-or30", "orb long", {"strategy": {"vwap_enabled": False, "orb_minutes": 30, "orb_r_multiple": 3.0},
                                             "risk": {"allow_short": False}}),
]


def lab(tmp_path, bars, when):
    return run_lab(bars, tmp_path / "lab", base=Config(symbols=SYMBOLS), grid=GRID, train=5, window=8, now=when)


def test_daily_run_seeds_then_scores_only_new_sessions_as_forward(tmp_path):
    days = trading_days(date(2026, 6, 26), 17)
    bars = generate_bars(SYMBOLS, days, seed=4, trend_prob=1.0)
    upto = lambda d: [b for b in bars if b.ts.date() <= d]  # noqa: E731

    first = lab(tmp_path, upto(days[-2]), datetime(2026, 6, 25, 16, 40, tzinfo=ET))
    rows = [json.loads(x) for x in (tmp_path / "lab" / "ledger.jsonl").read_text().splitlines()]
    # 16 sessions, 5 warm-up, 5 to train on: 6 reconstructed days, none pre-committed
    assert len(rows) == 6 and {r["kind"] for r in rows} == {"walkforward"}
    assert first["forward"]["days"] == 0 and first["champion"]["locked_after"] == days[-2].isoformat()
    locked = first["champion"]["variant"]

    again = lab(tmp_path, upto(days[-2]), datetime(2026, 6, 25, 18, 0, tzinfo=ET))
    assert again["new_rows"] == [] and len((tmp_path / "lab" / "ledger.jsonl").read_text().splitlines()) == 6
    assert again["champion"]["locked_at"] == first["champion"]["locked_at"]  # re-running does not re-date the lock

    second = lab(tmp_path, bars, datetime(2026, 6, 26, 16, 40, tzinfo=ET))
    assert [r["day"] for r in second["new_rows"]] == [days[-1].isoformat()]
    assert second["new_rows"][0]["kind"] == "forward" and second["new_rows"][0]["variant"] == locked
    assert second["forward"]["days"] == 1
    report = (tmp_path / "lab" / "REPORT.md").read_text()
    assert "Forward test ledger" in report and "| forward |" in report
    # earlier rows are never rewritten
    assert [json.loads(x) for x in (tmp_path / "lab" / "ledger.jsonl").read_text().splitlines()][:6] == rows


def test_forward_sessions_are_scored_again_once_a_later_session_exists(tmp_path):
    days = trading_days(date(2026, 6, 26), 18)
    bars = generate_bars(SYMBOLS, days, seed=4, trend_prob=1.0)
    upto = lambda d: [b for b in bars if b.ts.date() <= d]  # noqa: E731
    at = lambda d: datetime(d.year, d.month, d.day, 16, 40, tzinfo=ET)  # noqa: E731
    read = lambda name: [json.loads(x) for x in (tmp_path / "lab" / name).read_text().splitlines()]  # noqa: E731

    lab(tmp_path, upto(days[-3]), at(days[-3]))
    one = lab(tmp_path, upto(days[-2]), at(days[-2]))
    recorded = read("ledger.jsonl")
    assert recorded[-1]["kind"] == "forward" and recorded[-1]["day"] == days[-2].isoformat()
    # the session that just closed is the latest in the data: its bars may still be revised, so it waits
    assert one["settled"] is None and not (tmp_path / "lab" / "settled.jsonl").exists()

    # overnight the data source revises that session; the next run sees different bars for it
    other = generate_bars(SYMBOLS, days, seed=9, trend_prob=1.0)
    revised = sorted([b for b in bars if b.ts.date() != days[-2]] + [b for b in other if b.ts.date() == days[-2]],
                     key=lambda b: b.ts)
    two = lab(tmp_path, revised, at(days[-1]))
    settled = read("settled.jsonl")
    assert [(r["kind"], r["id"], r["day"]) for r in settled] == [("settings", recorded[-1]["variant"], days[-2].isoformat())]
    assert settled[0]["recorded_return_pct"] == recorded[-1]["return_pct"]
    assert settled[0]["return_pct"] != recorded[-1]["return_pct"]  # same settings, revised bars, a different day
    assert two["settled"]["days"] == 1 and two["settled"]["changed_days"] == 1
    assert two["settled"]["pending"] == [days[-1].isoformat()]
    assert read("ledger.jsonl")[: len(recorded)] == recorded  # the row written on the day is never changed
    assert "Settled re-score" in (tmp_path / "lab" / "REPORT.md").read_text()

    lab(tmp_path, revised, at(days[-1]) + timedelta(hours=2))
    assert read("settled.jsonl") == settled  # and a settled row is never rewritten or repeated


def test_revisions_counts_what_changed_in_the_previous_downloads_latest_session():
    from dataclasses import replace

    from desk.settle import describe_revisions, revisions

    days = trading_days(date(2026, 6, 26), 3)
    bars = generate_bars(SYMBOLS, days, seed=4)
    previous = [b for b in bars if b.ts.date() <= days[-2]]
    assert revisions([], bars) is None
    same = revisions(previous, bars)
    assert same["day"] == days[-2].isoformat() and same["volume_changed"] == same["price_changed"] == same["dropped"] == 0
    assert "did not change" in describe_revisions(same)

    last = [b for b in previous if b.ts.date() == days[-2]]
    revised = [b for b in bars if b.ts.date() != days[-2]]
    revised += [replace(b, volume=b.volume * 2) for b in last[:-2]] + [replace(last[-2], close=last[-2].close + 1.0)]
    r = revisions(previous, revised)  # every bar but two doubled in volume, one moved in price, one vanished
    assert (r["bars"], r["dropped"], r["price_changed"], r["volume_changed"]) == (len(last), 1, 1, len(last) - 2)
    assert 1.9 < r["volume_ratio"] <= 2.0 and "were dropped" in describe_revisions(r)


def test_lab_needs_enough_sessions(tmp_path):
    bars = generate_bars(SYMBOLS, trading_days(date(2026, 6, 26), 8), seed=4)
    with pytest.raises(ValueError, match="need more than"):
        lab(tmp_path, bars, datetime(2026, 6, 26, 17, 0, tzinfo=ET))


def test_long_entries_can_be_disabled():
    from desk.config import RiskConfig
    from desk.risk import RiskManager
    from helpers import DAY, signal

    r = RiskManager(RiskConfig(allow_long=False))
    r.start_day(DAY, 100_000.0)
    kw = dict(equity=100_000.0, open_positions=0, open_symbols=set(), avg_dollar_volume=1e9)
    assert r.check(signal(side="long"), **kw).reason == "long entries disabled"
    assert r.check(signal(side="short", stop=101, target=98), **kw).approved
