"""Alpaca bracket-order broker (paper endpoint by default).

The venue holds the stop and target legs, so protection survives this process
dying. Live trading needs an explicit double opt-in (see `require_live_opt_in`).
"""

from __future__ import annotations

import os
import re
import time as _time
from datetime import datetime

from ..http import HttpError, Transport, request_json
from ..models import ET, LONG, Bar, Order, Position, Trade

PAPER_URL = "https://paper-api.alpaca.markets"
LIVE_URL = "https://api.alpaca.markets"
LIVE_ENV = "DESK_LIVE_TRADING"
LIVE_PHRASE = "I_UNDERSTAND_THE_RISK"


def require_live_opt_in(confirm_flag: bool) -> None:
    """Refuse live trading unless both the env phrase and the CLI flag are present."""
    if os.environ.get(LIVE_ENV) != LIVE_PHRASE or not confirm_flag:
        raise PermissionError(
            f"live trading refused: set {LIVE_ENV}={LIVE_PHRASE} in the environment "
            "AND pass --confirm-live. Use --mode paper until you trust the results."
        )


_TS = re.compile(r"^(?P<head>[^.Z+]+?)(?P<frac>\.\d+)?(?P<zone>Z|[+-]\d\d:?\d\d)?$")


def _parse_ts(value: str | None) -> datetime | None:
    """Parse an RFC 3339 timestamp (nanoseconds allowed) into US/Eastern."""
    if not value:
        return None
    match = _TS.match(value.strip())
    if not match:
        return None
    frac = (match["frac"] or "")[:7]  # datetime keeps microseconds
    zone = match["zone"]
    zone = "+00:00" if zone in (None, "Z") else zone  # no zone given: the venue reports UTC
    try:
        return datetime.fromisoformat(f"{match['head']}{frac}{zone}").astimezone(ET)
    except ValueError:
        return None


class AlpacaBroker:
    live = True  # orders reach a real venue (paper or live account)

    def __init__(
        self,
        key_id: str,
        secret: str,
        *,
        paper: bool = True,
        transport: Transport | None = None,
        sleep=_time.sleep,
    ):
        if not key_id or not secret:
            raise ValueError("Alpaca credentials missing (APCA_API_KEY_ID / APCA_API_SECRET_KEY)")
        self.base = PAPER_URL if paper else LIVE_URL
        self.paper = paper
        self._headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret}
        self._transport = transport
        self._sleep = sleep
        self.positions: dict[str, Position] = {}
        self.pending: dict[str, Order] = {}
        # Positions the venue holds that this process did not open (a restart, a
        # manual trade). They count toward limits and are closed by every flatten.
        self.untracked: set[str] = set()
        self._venue_ids: dict[str, str] = {}  # symbol -> venue parent order id
        self._equity: float | None = None

    def _call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None, retries: int = 3):
        return request_json(
            method, self.base + path, headers=self._headers, params=params, body=body, retries=retries,
            transport=self._transport, sleep=self._sleep,
        )

    # ---- account -----------------------------------------------------------
    def account(self) -> dict:
        acct = self._call("GET", "/v2/account")
        self._equity = float(acct["equity"])
        return acct

    def equity(self) -> float:
        if self._equity is None:
            self.account()
        return float(self._equity)

    def day_start_equity(self) -> float:
        """Equity at the previous close: the baseline for the daily loss limit,
        so a mid-session restart does not hand the desk a fresh loss budget."""
        acct = self.account()
        return float(acct.get("last_equity") or acct["equity"])

    def clock(self) -> dict:
        return self._call("GET", "/v2/clock")

    def open_symbols(self) -> set[str]:
        return set(self.positions) | set(self.pending) | self.untracked

    def position_count(self) -> int:
        return len(self.open_symbols())

    # ---- order flow --------------------------------------------------------
    def submit(self, order: Order) -> None:
        body = {
            "symbol": order.symbol,
            "qty": str(order.qty),
            "side": "buy" if order.side == LONG else "sell",
            "type": "market",
            "time_in_force": "day",
            "order_class": "bracket",
            "take_profit": {"limit_price": f"{order.target:.2f}"},
            "stop_loss": {"stop_price": f"{order.stop:.2f}"},
            "client_order_id": order.id,
        }
        try:
            # Never auto-retry an order: a retry after a timeout could double it.
            resp = self._call("POST", "/v2/orders", body=body, retries=0)
        except Exception:
            # Ambiguous outcome (timeout, 5xx): ask the venue whether it has the order.
            resp = self._find_by_client_id(order.id)
            if resp is None:
                raise
        self._venue_ids[order.symbol] = resp["id"]
        self.pending[order.symbol] = order

    def _find_by_client_id(self, client_order_id: str) -> dict | None:
        try:
            found = self._call("GET", "/v2/orders:by_client_order_id", params={"client_order_id": client_order_id})
        except Exception:
            return None
        if not found or not found.get("id") or found.get("status") in ("rejected", "canceled", "expired"):
            return None
        return found

    def on_bar(self, bar: Bar) -> list[Trade]:  # fills happen at the venue
        return []

    def poll(self, ts: datetime) -> list[Trade]:
        """Reconcile local state with the venue; return round trips that closed."""
        self.account()
        venue_positions = {p["symbol"]: p for p in self._call("GET", "/v2/positions")}
        closed: list[Trade] = []
        for symbol in list(self.pending):
            order = self.pending[symbol]
            parent = self._order(symbol)
            status = parent.get("status")
            if status in ("filled", "partially_filled") and parent.get("filled_avg_price"):
                self.positions[symbol] = Position(
                    symbol=symbol,
                    side=order.side,
                    qty=int(float(parent.get("filled_qty") or order.qty)),
                    entry_price=float(parent["filled_avg_price"]),
                    entry_ts=_parse_ts(parent.get("filled_at")) or ts,
                    stop=order.stop,
                    target=order.target,
                    initial_stop=order.stop,
                    setup=order.setup,
                    order_id=order.id,
                )
                del self.pending[symbol]
            elif status in ("canceled", "expired", "rejected"):
                del self.pending[symbol]
                self._venue_ids.pop(symbol, None)
        for symbol in list(self.positions):
            if symbol in venue_positions:
                # Keep quantity in step with the venue (entries can fill in pieces).
                try:
                    self.positions[symbol].qty = abs(int(float(venue_positions[symbol].get("qty"))))
                except (TypeError, ValueError):
                    pass
                continue
            pos = self.positions.pop(symbol)
            exit_price, exit_ts, reason = self._exit_fill(symbol, pos, ts)
            pnl = (exit_price - pos.entry_price) * pos.qty * pos.direction
            risk = pos.initial_risk_per_share * pos.qty
            closed.append(
                Trade(
                    symbol=symbol,
                    side=pos.side,
                    qty=pos.qty,
                    setup=pos.setup,
                    entry_ts=pos.entry_ts,
                    entry_price=pos.entry_price,
                    exit_ts=exit_ts,
                    exit_price=exit_price,
                    exit_reason=reason,
                    pnl=pnl,
                    r_multiple=pnl / risk if risk > 0 else 0.0,
                )
            )
            self._venue_ids.pop(symbol, None)
        self.untracked = set(venue_positions) - set(self.positions) - set(self.pending)
        return closed

    def _order(self, symbol: str) -> dict:
        venue_id = self._venue_ids.get(symbol)
        if not venue_id:
            return {}
        try:
            return self._call("GET", f"/v2/orders/{venue_id}", params={"nested": "true"}) or {}
        except HttpError:
            return {}

    def _exit_fill(self, symbol: str, pos: Position, ts: datetime) -> tuple[float, datetime, str]:
        parent = self._order(symbol)
        for leg in parent.get("legs") or []:
            if leg.get("status") == "filled" and leg.get("filled_avg_price"):
                reason = "target" if leg.get("type") == "limit" else "stop"
                return float(leg["filled_avg_price"]), _parse_ts(leg.get("filled_at")) or ts, reason
        # Closed some other way (flatten, manual close): fall back to the stop as a
        # conservative estimate; the venue's own statement is the source of truth.
        return pos.stop, ts, "venue"

    def flatten_all(self, ts: datetime, reason: str, prices: dict[str, float] | None = None, *, checks: int = 5) -> list[Trade]:
        """Cancel every order, close every position in the account, and confirm it is flat.

        Always talks to the venue, whatever this process believes it holds.
        Raises if positions remain, so the caller can retry and alert.
        """
        self._call("DELETE", "/v2/orders")
        self._call("DELETE", "/v2/positions", params={"cancel_orders": "true"})
        remaining: list[str] = []
        for attempt in range(checks):
            remaining = sorted(p["symbol"] for p in self._call("GET", "/v2/positions"))
            if not remaining:
                break
            if attempt < checks - 1:
                self._sleep(1.0)
        if remaining:
            raise RuntimeError(f"flatten incomplete: venue still holds {', '.join(remaining)}")
        closed = []
        for symbol, pos in list(self.positions.items()):
            mark = (prices or {}).get(symbol, pos.entry_price)
            pnl = (mark - pos.entry_price) * pos.qty * pos.direction
            risk = pos.initial_risk_per_share * pos.qty
            closed.append(
                Trade(
                    symbol=symbol,
                    side=pos.side,
                    qty=pos.qty,
                    setup=pos.setup,
                    entry_ts=pos.entry_ts,
                    entry_price=pos.entry_price,
                    exit_ts=ts,
                    exit_price=mark,  # estimate; actual market fill is on the venue statement
                    exit_reason=reason,
                    pnl=pnl,
                    r_multiple=pnl / risk if risk > 0 else 0.0,
                )
            )
        self.positions.clear()
        self.pending.clear()
        self.untracked.clear()
        self._venue_ids.clear()
        return closed
