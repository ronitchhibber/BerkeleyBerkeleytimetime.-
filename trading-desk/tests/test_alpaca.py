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


def test_flatten_cancels_orders_and_closes_positions():
    t = FakeTransport([(207, []), (207, [])])
    b = AlpacaBroker("k", "s", transport=t)
    b.flatten_all(ts(15, 55), "flatten")
    assert [(c["method"], c["url"]) for c in t.calls] == [
        ("DELETE", PAPER_URL + "/v2/orders"),
        ("DELETE", PAPER_URL + "/v2/positions?cancel_orders=true"),
    ]


def test_parse_ts_handles_nanoseconds_and_z():
    assert _parse_ts(None) is None
    parsed = _parse_ts("2026-06-01T13:30:00.123456789Z")
    assert (parsed.hour, parsed.minute, parsed.microsecond) == (9, 30, 123456)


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
