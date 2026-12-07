"""Configuration: defaults in code, overrides from a TOML file, secrets from env."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import time
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent.parent
# The templates live next to the package in the source tree. A non-editable
# install does not ship them: use `pip install -e .`, or point DESK_TEMPLATES_DIR
# (or desk.templates_dir in the config) at the folder.
DEFAULT_TEMPLATES_DIR = Path(os.environ.get("DESK_TEMPLATES_DIR") or PKG_ROOT / "templates")


@dataclass
class RiskConfig:
    """Hard limits. Enforced in code; no research seat or model can loosen them."""

    risk_per_trade_pct: float = 0.5  # % of equity lost if the stop is hit
    max_position_pct: float = 25.0  # % of equity as notional in one name
    max_daily_loss_pct: float = 2.0  # halt + flatten for the day at this drawdown
    max_trades_per_day: int = 6
    max_open_positions: int = 3
    max_consecutive_losses: int = 3  # halt for the day
    min_reward_risk: float = 1.5
    min_price: float = 5.0
    min_avg_dollar_volume: float = 20_000_000.0
    first_entry: time = time(9, 35)
    last_entry: time = time(15, 30)
    flatten_at: time = time(15, 55)
    symbol_cooldown_minutes: int = 30  # after a stop-out in that symbol
    allow_short: bool = True
    allow_long: bool = True
    # Pattern-day-trader guard: block the 4th day trade in 5 sessions under the
    # equity threshold. Turn on if your account type and broker apply the rule.
    pdt_guard: bool = False
    pdt_equity_threshold: float = 25_000.0


@dataclass
class StrategyConfig:
    timeframe_minutes: int = 5
    warmup_days: int = 5  # sessions of history needed before trading a symbol
    # Opening-range breakout
    orb_enabled: bool = True
    orb_minutes: int = 15
    orb_volume_mult: float = 1.2
    orb_last_entry: time = time(11, 30)
    orb_r_multiple: float = 2.0
    # VWAP trend pullback
    vwap_enabled: bool = True
    vwap_first_entry: time = time(10, 0)
    vwap_last_entry: time = time(15, 0)
    vwap_r_multiple: float = 2.0
    vwap_max_per_side: int = 2
    vwap_cooloff_bars: int = 6
    # Stop distance clamps, in multiples of intraday ATR
    min_stop_atr: float = 0.75
    max_stop_atr: float = 2.5
    # Research-only strategies from desk/playbook.py: {name: {param: value}}.
    # They run in the lab; the research seats only know the two setups above.
    experimental: dict = field(default_factory=dict)


@dataclass
class BrokerConfig:
    starting_cash: float = 100_000.0
    slippage_bps: float = 2.0  # adverse, on market entries and stop exits
    commission_per_share: float = 0.0
    # Simulator-only: move the stop to entry after this many R (0 = off). The Alpaca
    # broker does not replace stops, so leave it off to keep backtests like live.
    breakeven_at_r: float = 0.0


@dataclass
class DeskConfig:
    """How the six research seats are run."""

    llm: str = "auto"  # auto | mock | xai | anthropic
    watchlist_size: int = 8
    intraday_gate: bool = True  # Risk Manager re-checks each ticket before entry
    # If a seat's model call fails: "stand_down" = no new trades (fail closed),
    # "rules_only" = trade the deterministic setups without research input.
    on_failure: str = "stand_down"
    templates_dir: str = str(DEFAULT_TEMPLATES_DIR)
    workspace: str = "workspace"


@dataclass
class Config:
    symbols: list[str] = field(
        default_factory=lambda: ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMD", "TSLA", "META", "AMZN", "GOOGL"]
    )
    risk: RiskConfig = field(default_factory=RiskConfig)
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    broker: BrokerConfig = field(default_factory=BrokerConfig)
    desk: DeskConfig = field(default_factory=DeskConfig)


def _parse_time(value) -> time:
    if isinstance(value, time):
        return value
    hh, mm = str(value).split(":")[:2]
    return time(int(hh), int(mm))


def _apply(obj, data: dict, path: str = "") -> None:
    known = {f.name: f for f in fields(obj)}
    for key, value in data.items():
        if key not in known:
            raise ValueError(f"unknown config key: {path}{key}")
        current = getattr(obj, key)
        if is_dataclass(current):
            if not isinstance(value, dict):
                raise ValueError(f"config section {path}{key} must be a table")
            _apply(current, value, f"{path}{key}.")
        elif isinstance(current, time):
            setattr(obj, key, _parse_time(value))
        elif isinstance(current, bool):
            if not isinstance(value, bool):
                raise ValueError(f"{path}{key} must be true or false")
            setattr(obj, key, value)
        elif isinstance(current, (int, float)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{path}{key} must be a number")
            setattr(obj, key, type(current)(value))
        elif isinstance(current, dict):
            if not isinstance(value, dict):
                raise ValueError(f"{path}{key} must be a table")
            setattr(obj, key, value)
        elif isinstance(current, list):
            if not isinstance(value, list):
                raise ValueError(f"{path}{key} must be a list")
            setattr(obj, key, [str(v).upper() if key == "symbols" else v for v in value])
        else:
            setattr(obj, key, value)


def validate(cfg: Config) -> None:
    r = cfg.risk
    problems = []
    if not 0 < r.risk_per_trade_pct <= 2:
        problems.append("risk.risk_per_trade_pct must be in (0, 2]")
    if not 0 < r.max_daily_loss_pct <= 10:
        problems.append("risk.max_daily_loss_pct must be in (0, 10]")
    if not 0 < r.max_position_pct <= 100:
        problems.append("risk.max_position_pct must be in (0, 100]")
    if r.max_trades_per_day < 1 or r.max_open_positions < 1:
        problems.append("risk.max_trades_per_day and max_open_positions must be >= 1")
    if not r.first_entry < r.last_entry < r.flatten_at:
        problems.append("risk times must satisfy first_entry < last_entry < flatten_at")
    if cfg.strategy.timeframe_minutes not in (1, 5, 15):
        problems.append("strategy.timeframe_minutes must be 1, 5 or 15")
    if cfg.desk.on_failure not in ("stand_down", "rules_only"):
        problems.append("desk.on_failure must be stand_down or rules_only")
    if cfg.desk.llm not in ("auto", "mock", "xai", "anthropic"):
        problems.append("desk.llm must be auto, mock, xai or anthropic")
    if not cfg.symbols:
        problems.append("symbols must not be empty")
    if problems:
        raise ValueError("invalid config: " + "; ".join(problems))


def load_config(path: str | os.PathLike | None = None) -> Config:
    cfg = Config()
    candidate = Path(path) if path else Path("desk.toml")
    if candidate.exists():
        with candidate.open("rb") as fh:
            _apply(cfg, tomllib.load(fh))
    elif path:
        raise FileNotFoundError(f"config file not found: {path}")
    validate(cfg)
    return cfg


def load_dotenv(path: str | os.PathLike = ".env") -> None:
    """Minimal .env reader; existing environment variables win."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        if value:
            os.environ.setdefault(key.strip(), value)
