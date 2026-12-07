import pytest

from desk.broker.alpaca import LIVE_ENV, LIVE_PHRASE, LIVE_URL, PAPER_URL, AlpacaBroker, _parse_ts, require_live_opt_in
from desk.data.alpaca import AlpacaData
from desk.models import Order

from helpers import ts
from test_llm import FakeTransport


def order(symbol="AAPL", side="long", qty=10, stop=198.123, target=204.0):
    return Order("desk-1", symbol, side, qty, stop, target, "orb", ts(10, 0), 200.0)


def test_live_requires_both_env_phrase_and_flag(monkeypatch):
    monkeypatch.delenv(LIVE_ENV, raising=False)
    with pytest.raises(PermissionError):
        require_live_opt_in(True)
    monkeypatch.setenv(LIVE_ENV, "yes")
    with pytest.raises(PermissionError):
        require_live_opt_in(True)
    monkeypatch.setenv(LIVE_ENV, LIVE_PHRASE)
    with pytest.raises(PermissionError):
        require_live_opt_in(False)
    require_live_opt_in(True)


def test_paper_is_the_default_endpoint_and_keys_are_required():
    assert AlpacaBroker("k", "s").base == PAPER_URL
    assert AlpacaBroker("k", "s", paper=False).base == LIVE_URL
    with pytest.raises(ValueError):
        AlpacaBroker("", "")


def test_submit_sends_a_bracket_order():
    t = FakeTransport([(200, {"id": "venue-1"})])
    b = AlpacaBroker("key", "secret", transport=t)
    b.submit(order())
    call = t.calls[0]
    assert call["method"] == "POST" and call["url"] == PAPER_URL + "/v2/orders"
    assert call["headers"]["APCA-API-KEY-ID"] == "key" and call["headers"]["APCA-API-SECRET-KEY"] == "secret"
    assert call["body"] == {
        "symbol": "AAPL", "qty": "10", "side": "buy", "type": "market", "time_in_force": "day",
        "order_class": "bracket", "take_profit": {"limit_price": "204.00"}, "stop_loss": {"stop_price": "198.12"},
        "client_order_id": "desk-1",
    }
    assert b.open_symbols() == {"AAPL"} and b.position_count() == 1


def test_poll_tracks_fill_then_exit_from_the_bracket_leg():
    t = FakeTransport(
        [
            (200, {"id": "venue-1"}),  # submit
            (200, {"equity": "100000"}),  # poll 1: account
            (200, [{"symbol": "AAPL"}]),  # positions
            (200, {"status": "filled", "filled_avg_price": "200.10", "filled_qty": "10",
                   "filled_at": "2026-06-01T14:00:01.123456789Z"}),
            (200, {"equity": "100035"}),  # poll 2: account
            (200, []),  # positions: flat
            (200, {"status": "filled", "legs": [
                {"type": "limit", "status": "filled", "filled_avg_price": "204.00", "filled_at": "2026-06-01T15:00:00Z"},
                {"type": "stop", "status": "canceled"}]}),
        ]
    )
    b = AlpacaBroker("k", "s", transport=t)
    b.submit(order())
    assert b.poll(ts(10, 5)) == []
    assert b.positions["AAPL"].entry_price == 200.10 and not b.pending
    assert b.positions["AAPL"].entry_ts.hour == 10  # 14:00Z -> 10:00 ET
    closed = b.poll(ts(11, 5))
    assert len(closed) == 1
    trade = closed[0]
    assert trade.exit_reason == "target" and trade.exit_price == 204.0
    assert trade.pnl == pytest.approx(39.0)
    assert b.equity() == 100035.0 and b.position_count() == 0


def test_flatten_always_hits_the_venue_and_confirms_flat():
    t = FakeTransport([(207, []), (207, []), (200, [{"symbol": "AAPL"}]), (200, [])])
    b = AlpacaBroker("k", "s", transport=t, sleep=lambda s: None)
    assert b.position_count() == 0  # nothing tracked locally; the DELETEs are sent anyway
    b.flatten_all(ts(15, 55), "flatten")
    assert [(c["method"], c["url"]) for c in t.calls] == [
        ("DELETE", PAPER_URL + "/v2/orders"),
        ("DELETE", PAPER_URL + "/v2/positions?cancel_orders=true"),
        ("GET", PAPER_URL + "/v2/positions"),
        ("GET", PAPER_URL + "/v2/positions"),
    ]


def test_flatten_raises_when_the_venue_is_still_holding():
    t = FakeTransport([(207, []), (207, [])] + [(200, [{"symbol": "TSLA"}])] * 3)
    b = AlpacaBroker("k", "s", transport=t, sleep=lambda s: None)
    b.untracked = {"TSLA"}
    with pytest.raises(RuntimeError, match="still holds TSLA"):
        b.flatten_all(ts(15, 55), "flatten", checks=3)
    assert b.untracked == {"TSLA"}  # local state is not cleared on failure


def test_order_post_is_never_retried_and_ambiguous_submits_are_looked_up():
    # 503 on the POST: no retry; the venue is asked whether it has the order. It does.
    t = FakeTransport([(503, {}), (200, {"id": "venue-9", "status": "accepted"})])
    b = AlpacaBroker("k", "s", transport=t, sleep=lambda s: None)
    b.submit(order())
    assert [c["method"] for c in t.calls] == ["POST", "GET"]
    assert "orders:by_client_order_id?client_order_id=desk-1" in t.calls[1]["url"]
    assert b.open_symbols() == {"AAPL"} and b._venue_ids["AAPL"] == "venue-9"
    # 503 on the POST and the venue has no such order: the failure surfaces, nothing is tracked.
    t = FakeTransport([(503, {}), (404, {"message": "order not found"})])
    b = AlpacaBroker("k", "s", transport=t, sleep=lambda s: None)
    with pytest.raises(Exception):
        b.submit(order())
    assert b.position_count() == 0 and [c["method"] for c in t.calls] == ["POST", "GET"]


def test_untracked_venue_positions_count_toward_limits():
    t = FakeTransport([(200, {"equity": "50000", "last_equity": "51000"}), (200, [{"symbol": "TSLA", "qty": "5"}])])
    b = AlpacaBroker("k", "s", transport=t)
    assert b.poll(ts(9, 30)) == []
    assert b.untracked == {"TSLA"} and b.open_symbols() == {"TSLA"} and b.position_count() == 1


def test_day_start_equity_is_the_prior_close():
    t = FakeTransport([(200, {"equity": "98000", "last_equity": "100000"})])
    assert AlpacaBroker("k", "s", transport=t).day_start_equity() == 100000.0


def test_partial_fill_quantity_follows_the_venue():
    t = FakeTransport([
        (200, {"id": "v1"}),
        (200, {"equity": "1"}), (200, [{"symbol": "AAPL", "qty": "4"}]),
        (200, {"status": "partially_filled", "filled_avg_price": "200", "filled_qty": "4"}),
        (200, {"equity": "1"}), (200, [{"symbol": "AAPL", "qty": "10"}]),
    ])
    b = AlpacaBroker("k", "s", transport=t)
    b.submit(order())
    b.poll(ts(10, 5))
    assert b.positions["AAPL"].qty == 4
    b.poll(ts(10, 10))
    assert b.positions["AAPL"].qty == 10


@pytest.mark.parametrize("machine_tz", ["UTC", "America/Los_Angeles", "Asia/Tokyo"])
def test_parse_ts_is_independent_of_the_machine_timezone(machine_tz, monkeypatch):
    import time

    monkeypatch.setenv("TZ", machine_tz)
    time.tzset()
    try:
        assert _parse_ts(None) is None and _parse_ts("garbage in") is None
        for text in ("2026-06-01T13:30:00.123456789Z", "2026-06-01T09:30:00.123456789-04:00",
                     "2026-06-01T13:30:00.123456Z", "2026-06-01T13:30:00.123456+00:00"):
            parsed = _parse_ts(text)
            assert (parsed.hour, parsed.minute, parsed.microsecond) == (9, 30, 123456), text
        assert _parse_ts("2026-06-01T13:30:00Z").hour == 9
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


def test_data_bars_paginate_filter_hours_and_sort():
    page1 = {"bars": {"MSFT": [{"t": "2026-06-01T13:30:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100}],
                      "AAPL": [{"t": "2026-06-01T13:30:00Z", "o": 5, "h": 6, "l": 4, "c": 5.5, "v": 200},
                               {"t": "2026-06-01T12:00:00Z", "o": 9, "h": 9, "l": 9, "c": 9, "v": 1}]},
             "next_page_token": "tok"}
    page2 = {"bars": {"AAPL": [{"t": "2026-06-01T13:35:00Z", "o": 5.5, "h": 6, "l": 5, "c": 5.8, "v": 300}]},
             "next_page_token": None}
    t = FakeTransport([(200, page1), (200, page2)])
    data = AlpacaData("k", "s", transport=t)
    bars = data.bars(["AAPL", "MSFT"], ts(9, 30), ts(16, 0))
    assert [(b.symbol, b.ts.hour, b.ts.minute) for b in bars] == [("AAPL", 9, 30), ("MSFT", 9, 30), ("AAPL", 9, 35)]
    assert "timeframe=5Min" in t.calls[0]["url"] and "feed=iex" in t.calls[0]["url"]
    assert "page_token=tok" in t.calls[1]["url"]


def test_data_news_and_latest_trades():
    t = FakeTransport([
        (200, {"news": [{"headline": "AAPL up", "summary": "s", "source": "wire", "symbols": ["AAPL", "ZZZ"]}]}),
        (200, {"trades": {"AAPL": {"p": 201.5}, "MSFT": {"p": 0}}}),
    ])
    data = AlpacaData("k", "s", transport=t)
    news = data.news(["AAPL", "MSFT"], ts(8, 0))
    assert news["AAPL"][0]["headline"] == "AAPL up" and news["MSFT"] == []
    assert data.latest_trades(["AAPL", "MSFT"]) == {"AAPL": 201.5}
