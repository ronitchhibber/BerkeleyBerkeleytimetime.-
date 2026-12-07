"""Plain data types shared by the whole desk."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
SESSION_OPEN = time(9, 30)
SESSION_CLOSE = time(16, 0)

LONG = "long"
SHORT = "short"


@dataclass(frozen=True, slots=True)
class Bar:
    """One OHLCV bar. `ts` is the bar's START, timezone-aware, in US/Eastern."""

    symbol: str
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    def end(self, tf_minutes: int) -> datetime:
        return self.ts + timedelta(minutes=tf_minutes)


@dataclass(slots=True)
class Signal:
    """A candidate trade produced by a deterministic strategy at a bar close."""

    symbol: str
    side: str  # LONG | SHORT
    setup: str
    ts: datetime  # time the signal fired (the bar's close time)
    entry: float  # reference price (the signal bar's close)
    stop: float
    target: float
    reason: str
    features: dict = field(default_factory=dict)

    @property
    def risk_per_share(self) -> float:
        return abs(self.entry - self.stop)

    @property
    def reward_risk(self) -> float:
        risk = self.risk_per_share
        return abs(self.target - self.entry) / risk if risk > 0 else 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ts"] = self.ts.isoformat()
        return d


@dataclass(slots=True)
class Order:
    """A bracket order: market entry with an attached stop and target."""

    id: str
    symbol: str
    side: str
    qty: int
    stop: float
    target: float
    setup: str
    created_ts: datetime
    ref_entry: float
    meta: dict = field(default_factory=dict)


@dataclass(slots=True)
class Position:
    symbol: str
    side: str
    qty: int
    entry_price: float
    entry_ts: datetime
    stop: float
    target: float
    initial_stop: float
    setup: str
    order_id: str
    fees: float = 0.0
    moved_to_breakeven: bool = False

    @property
    def direction(self) -> int:
        return 1 if self.side == LONG else -1

    @property
    def initial_risk_per_share(self) -> float:
        return abs(self.entry_price - self.initial_stop)

    def unrealized(self, price: float) -> float:
        return (price - self.entry_price) * self.qty * self.direction


@dataclass(slots=True)
class Trade:
    """A closed round trip."""

    symbol: str
    side: str
    qty: int
    setup: str
    entry_ts: datetime
    entry_price: float
    exit_ts: datetime
    exit_price: float
    exit_reason: str  # stop | target | flatten | halt | venue
    pnl: float  # net of fees
    r_multiple: float
    fees: float = 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["entry_ts"] = self.entry_ts.isoformat()
        d["exit_ts"] = self.exit_ts.isoformat()
        return d
