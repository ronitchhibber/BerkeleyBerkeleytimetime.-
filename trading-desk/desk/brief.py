"""The morning brief: the one artifact the research desk hands to the engine."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .models import LONG, SHORT, Signal
from .strategies import SETUPS

BIASES = ("long", "short", "both", "avoid")
# Only the code-built rules-only brief uses this; briefs parsed from model output are
# filtered to SETUPS, so a model cannot grant itself every setup.
ANY_SETUP = "*"


def clamp(value, lo: float, hi: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return min(max(number, lo), hi)


def choice(value, options: tuple[str, ...], default: str) -> str:
    text = str(value).strip().lower() if value is not None else ""
    return text if text in options else default


@dataclass(slots=True)
class TickerCall:
    symbol: str
    score: float = 50.0
    bias: str = "both"
    size_multiplier: float = 1.0
    allowed_setups: tuple[str, ...] = SETUPS
    thesis: str = ""

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "score": round(self.score, 1),
            "bias": self.bias,
            "size_multiplier": round(self.size_multiplier, 2),
            "allowed_setups": list(self.allowed_setups),
            "thesis": self.thesis,
        }


@dataclass(slots=True)
class Brief:
    day: str
    regime: str = "unknown"
    summary: str = ""
    no_trade_day: bool = False
    tickers: dict[str, TickerCall] = field(default_factory=dict)
    source: str = "rules-only"

    # ---- constructors ------------------------------------------------------
    @classmethod
    def rules_only(cls, day: str, symbols: list[str], note: str = "") -> "Brief":
        return cls(
            day=day,
            summary=note or "No research input; deterministic setups only.",
            tickers={s: TickerCall(symbol=s, allowed_setups=(ANY_SETUP,)) for s in symbols},
            source="rules-only",
        )

    @classmethod
    def stand_down(cls, day: str, reason: str) -> "Brief":
        return cls(day=day, summary=f"Standing down: {reason}", no_trade_day=True, source="stand-down")

    @classmethod
    def from_dict(cls, data: dict, *, day: str, universe: list[str] | None = None, source: str = "import") -> "Brief":
        """Build a brief from untrusted JSON, clamping every field to its legal range."""
        if not isinstance(data, dict):
            raise ValueError("brief must be a JSON object")
        body = data.get("brief") if isinstance(data.get("brief"), dict) else data
        allowed = {s.upper() for s in universe} if universe else None
        tickers: dict[str, TickerCall] = {}
        for raw in body.get("tickers") or []:
            if not isinstance(raw, dict):
                continue
            symbol = str(raw.get("symbol", "")).strip().upper()
            if not symbol or (allowed is not None and symbol not in allowed):
                continue
            setups = tuple(s for s in (raw.get("allowed_setups") or SETUPS) if s in SETUPS) or ()
            bias = choice(raw.get("bias"), BIASES, "avoid")
            tickers[symbol] = TickerCall(
                symbol=symbol,
                score=clamp(raw.get("score"), 0, 100, 50.0),
                bias=bias if setups else "avoid",
                # Missing means "no cut"; present but unreadable means zero (fail closed).
                size_multiplier=1.0 if raw.get("size_multiplier") is None
                else clamp(raw.get("size_multiplier"), 0.0, 1.0, 0.0),
                allowed_setups=setups,
                thesis=str(raw.get("thesis", ""))[:600],
            )
        return cls(
            day=str(body.get("day") or day),
            regime=str(body.get("regime", "unknown"))[:80],
            summary=str(body.get("summary", ""))[:2000],
            no_trade_day=bool(body.get("no_trade_day", False)),
            tickers=tickers,
            source=source,
        )

    @classmethod
    def load(cls, path: str | Path, *, day: str, universe: list[str] | None = None) -> "Brief":
        return cls.from_dict(json.loads(Path(path).read_text()), day=day, universe=universe, source="import")

    # ---- use ---------------------------------------------------------------
    def allows(self, signal: Signal) -> tuple[bool, float, str]:
        """(allowed, size multiplier, reason) for a candidate trade."""
        if self.no_trade_day:
            return False, 0.0, "desk called a no-trade day"
        call = self.tickers.get(signal.symbol)
        if call is None:
            return False, 0.0, "not on the desk watchlist"
        if call.bias == "avoid" or call.size_multiplier <= 0:
            return False, 0.0, "desk says avoid"
        if ANY_SETUP not in call.allowed_setups and signal.setup not in call.allowed_setups:
            return False, 0.0, f"setup {signal.setup} not allowed by the desk"
        if call.bias == "long" and signal.side != LONG:
            return False, 0.0, "against desk bias (long only)"
        if call.bias == "short" and signal.side != SHORT:
            return False, 0.0, "against desk bias (short only)"
        return True, call.size_multiplier, "in line with the brief"

    def to_dict(self) -> dict:
        return {
            "brief": {
                "day": self.day,
                "regime": self.regime,
                "summary": self.summary,
                "no_trade_day": self.no_trade_day,
                "source": self.source,
                "tickers": [c.to_dict() for c in sorted(self.tickers.values(), key=lambda c: -c.score)],
            }
        }

    def to_markdown(self) -> str:
        lines = [f"# Morning brief: {self.day}", "", f"- Source: {self.source}", f"- Regime: {self.regime}"]
        lines.append(f"- Trading today: {'NO (stand down)' if self.no_trade_day else 'yes'}")
        if self.summary:
            lines += ["", self.summary]
        if self.tickers:
            lines += ["", "| Symbol | Score | Bias | Size x | Setups | Thesis |", "|---|---|---|---|---|---|"]
            for c in sorted(self.tickers.values(), key=lambda c: -c.score):
                thesis = c.thesis.replace("|", "/").replace("\n", " ")
                lines.append(
                    f"| {c.symbol} | {c.score:.0f} | {c.bias} | {c.size_multiplier:.2f} | "
                    f"{', '.join(c.allowed_setups) or '-'} | {thesis} |"
                )
        return "\n".join(lines) + "\n"
