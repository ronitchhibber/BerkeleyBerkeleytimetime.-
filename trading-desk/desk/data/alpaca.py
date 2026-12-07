"""Alpaca market data: historical/intraday bars and news."""

from __future__ import annotations

from datetime import datetime, timezone

from ..http import Transport, request_json
from ..models import ET, SESSION_CLOSE, SESSION_OPEN, Bar

DATA_URL = "https://data.alpaca.markets"
_TIMEFRAMES = {1: "1Min", 5: "5Min", 15: "15Min"}


class AlpacaData:
    def __init__(self, key_id: str, secret: str, *, feed: str = "iex", transport: Transport | None = None):
        if not key_id or not secret:
            raise ValueError("Alpaca credentials missing (APCA_API_KEY_ID / APCA_API_SECRET_KEY)")
        self._headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret}
        self.feed = feed
        self._transport = transport

    def bars(
        self,
        symbols: list[str],
        start: datetime,
        end: datetime | None = None,
        *,
        tf_minutes: int = 5,
        regular_hours_only: bool = True,
    ) -> list[Bar]:
        """Bars for `symbols` in [start, end], sorted by (timestamp, symbol)."""
        params = {
            "symbols": ",".join(symbols),
            "timeframe": _TIMEFRAMES[tf_minutes],
            "start": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end": end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if end else None,
            "limit": 10000,
            "adjustment": "raw",
            "feed": self.feed,
            "sort": "asc",
        }
        out: list[Bar] = []
        while True:
            page = request_json(
                "GET", f"{DATA_URL}/v2/stocks/bars", headers=self._headers, params=params, transport=self._transport
            )
            for symbol, rows in ((page or {}).get("bars") or {}).items():
                for row in rows:
                    ts = datetime.fromisoformat(row["t"].replace("Z", "+00:00")).astimezone(ET)
                    if regular_hours_only and not (SESSION_OPEN <= ts.time() < SESSION_CLOSE):
                        continue
                    out.append(
                        Bar(
                            symbol=symbol,
                            ts=ts,
                            open=float(row["o"]),
                            high=float(row["h"]),
                            low=float(row["l"]),
                            close=float(row["c"]),
                            volume=float(row["v"]),
                        )
                    )
            token = (page or {}).get("next_page_token")
            if not token:
                break
            params["page_token"] = token
        out.sort(key=lambda b: (b.ts, b.symbol))
        return out

    def latest_trades(self, symbols: list[str]) -> dict[str, float]:
        """Latest trade price per symbol (used for pre-market gap estimates)."""
        page = request_json(
            "GET",
            f"{DATA_URL}/v2/stocks/trades/latest",
            headers=self._headers,
            params={"symbols": ",".join(symbols), "feed": self.feed},
            transport=self._transport,
        )
        return {sym: float(t["p"]) for sym, t in ((page or {}).get("trades") or {}).items() if t.get("p")}

    def news(self, symbols: list[str], since: datetime, limit: int = 50) -> dict[str, list[dict]]:
        """Recent headlines grouped by symbol."""
        page = request_json(
            "GET",
            f"{DATA_URL}/v1beta1/news",
            headers=self._headers,
            params={
                "symbols": ",".join(symbols),
                "start": since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "limit": limit,
                "sort": "desc",
            },
            transport=self._transport,
        )
        grouped: dict[str, list[dict]] = {s: [] for s in symbols}
        for item in (page or {}).get("news") or []:
            entry = {
                "headline": item.get("headline"),
                "summary": (item.get("summary") or "")[:400],
                "source": item.get("source"),
                "created_at": item.get("created_at"),
                "url": item.get("url"),
            }
            for sym in item.get("symbols") or []:
                if sym in grouped and len(grouped[sym]) < 8:
                    grouped[sym].append(entry)
        return grouped
