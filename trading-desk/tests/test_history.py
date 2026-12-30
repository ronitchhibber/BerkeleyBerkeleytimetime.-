"""The long-history check of tracked signals on daily bars (desk/history.py)."""

import json
from datetime import date, datetime, timedelta, timezone

from desk.data.yahoo import fetch_daily, parse_daily
from desk.experiments import register_track, retire_track
from desk.history import check_signal, daily_reversal_picks, overnight_tug_picks, read_history, render_history, run_history
from desk.models import ET

TUG = {"lookback_days": 3, "min_days": 2, "n": 1, "min_excess_pct": 0.05}
REV = {"min_move_pct": 2.0, "benchmark": "SPY", "include_gap": True, "lookback_days": 1}


def days(n, start=date(2020, 1, 6)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def path(day_list, night_pct, day_pct, start=100.0, dividend=None):
    """Daily rows for one name that moves night_pct overnight and day_pct during every session."""
    rows, close = [], start
    for d in day_list:
        o = close * (1 + night_pct / 100.0)
        close = o * (1 + day_pct / 100.0)
        rows.append({"day": d, "open": o, "high": max(o, close), "low": min(o, close), "close": close,
                     "dividend": (dividend or {}).get(d, 0.0)})
    return rows


def tug_market(n=40):
    """UP is bid up every night and sold every day; DOWN is the mirror image; two flat names."""
    d = days(n)
    return {"UP": path(d, +0.5, -0.4), "DOWN": path(d, -0.5, +0.4), "FLAT": path(d, 0.0, 0.0), "SPY": path(d, 0.0, 0.0)}


def test_parse_daily_keeps_complete_rows_and_attaches_dividends():
    stamp = lambda y, m, d: int(datetime(y, m, d, 14, 30, tzinfo=timezone.utc).timestamp())  # noqa: E731
    payload = {"chart": {"result": [{
        "timestamp": [stamp(2024, 3, 4), stamp(2024, 3, 5), stamp(2024, 3, 6)],
        "indicators": {"quote": [{"open": [10.0, None, 11.0], "high": [10.5, 11.0, 11.2], "low": [9.9, 10.0, 10.8],
                                  "close": [10.2, 10.9, 11.1], "volume": [1, 2, 3]}]},
        "events": {"dividends": {"x": {"amount": 0.25, "date": stamp(2024, 3, 6)}}},
    }]}}
    rows = parse_daily("AAA", payload)
    assert [r["day"] for r in rows] == ["2024-03-04", "2024-03-06"]
    assert rows[0]["dividend"] == 0.0 and rows[1]["dividend"] == 0.25
    assert rows[1]["open"] == 11.0 and rows[1]["close"] == 11.1


def test_fetch_daily_asks_for_daily_bars_with_dividends_and_sends_no_personal_details():
    seen = []

    def transport(method, url, headers, body, timeout):
        seen.append((url, headers))
        return 200, json.dumps({"chart": {"result": [{"timestamp": [1709562600],
                                "indicators": {"quote": [{"open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0]}]}}]}}).encode()

    out = fetch_daily(["AAA"], years=5, transport=transport)
    assert len(out["AAA"]) == 1
    url, headers = seen[0]
    assert "interval=1d" in url and "range=5y" in url and "events=div" in url
    assert set(headers) <= {"User-Agent", "Accept"} and "@" not in json.dumps(headers)


def test_overnight_tug_picks_short_the_name_bid_up_at_night_and_buy_the_one_sold():
    table = tug_market()
    assert overnight_tug_picks(table, 2, TUG) == {}  # not enough prior nights yet
    assert overnight_tug_picks(table, 10, TUG) == {"UP": "short", "DOWN": "long"}


def test_overnight_tug_picks_use_prior_nights_only_and_add_the_dividend_back():
    d = days(12)
    table = {"A": path(d, 0.0, 0.0), "B": path(d, 0.0, 0.0), "C": path(d, 0.0, 0.0)}
    table["A"][10]["open"] *= 1.05  # a gap on the day itself must not count
    assert overnight_tug_picks(table, 10, TUG) == {}
    # a 1.00 dividend exactly offsets a 1.00 drop at the open: not an overnight fall
    table["B"][8]["open"] -= 1.0
    table["B"][8]["dividend"] = 1.0
    assert overnight_tug_picks(table, 10, TUG) == {}
    table["B"][8]["dividend"] = 0.0
    assert overnight_tug_picks(table, 10, TUG).get("B") == "long"


def test_daily_reversal_picks_fade_a_wide_move_against_the_benchmark_including_the_gap():
    d = days(6)
    table = {"SPY": path(d, 0.0, 0.0), "HOT": path(d, 0.0, 0.0), "COLD": path(d, 0.0, 0.0), "MEH": path(d, 0.0, 0.0)}
    table["HOT"][4]["close"] *= 1.02   # +2% yesterday ...
    table["HOT"][5]["open"] = table["HOT"][4]["close"] * 1.01  # ... and +1% more at today's open
    table["COLD"][5]["open"] *= 0.97   # -3% gap this morning
    table["MEH"][5]["open"] *= 1.01    # too small to trade
    assert daily_reversal_picks(table, 5, REV) == {"HOT": "short", "COLD": "long"}
    assert daily_reversal_picks(table, 5, {**REV, "include_gap": False}) == {"HOT": "short"}
    assert "SPY" not in daily_reversal_picks(table, 5, {**REV, "min_move_pct": 0.0})


def test_check_signal_trades_open_to_close_net_of_slippage_and_stops_at_the_cutoff():
    daily = tug_market(40)
    all_days = days(40)
    cutoff = all_days[30]
    c = check_signal("overnight_tug", TUG, daily, cutoff=cutoff, slippage_bps=2.0)
    assert c["sessions"] == 30 and c["last_day"] == all_days[29]
    assert c["days"] == 26 and c["trades"] == 52  # days 4..29, one long and one short each
    assert abs(c["gross_avg_pct"] - 0.4) < 0.01 and abs(c["avg_pct"] - 0.36) < 0.01
    assert abs(c["day_avg_pct"] - c["avg_pct"]) < 1e-9  # two trades every day, so the two averages agree
    assert c["long"]["trades"] == c["short"]["trades"] == 26 and c["win_rate"] == 1.0
    assert c["positive_years"] == len(c["years"]) == 1


def test_check_signal_does_not_call_a_losing_signal_supported():
    d = days(300)
    daily = {"UP": path(d, +0.5, +0.4), "DOWN": path(d, -0.5, -0.4), "FLAT": path(d, 0.0, 0.0), "SPY": path(d, 0.0, 0.0)}
    c = check_signal("overnight_tug", TUG, daily, cutoff="2999-01-01")
    assert c["avg_pct"] < 0 and c["supported"] is False and c["positive_years"] == 0
    assert set(c["years"]) == {"2020", "2021"}


def test_run_history_checks_only_active_tracks_with_a_daily_signal_and_renders(tmp_path):
    now = datetime(2026, 12, 29, 20, tzinfo=ET)
    register_track(tmp_path, "E900", "overnight_tug", TUG, {}, "h", now)
    register_track(tmp_path, "E901", "pdh_fail", {"reverse": True}, {}, "h", now)   # needs intraday bars
    register_track(tmp_path, "E902", "daily_reversal", REV, {}, "h", now)
    retire_track(tmp_path, "daily_reversal-E902", "test", now)
    out = run_history(tug_market(40), tmp_path, cutoff="2999-01-01", now=now)
    assert list(out["checks"]) == ["overnight_tug-E900"]
    assert read_history(tmp_path) == out
    text = "\n".join(render_history(out))
    assert "overnight_tug-E900" in text and "Nothing is promoted or retired" in text
    assert render_history({"checks": {}}) == []
