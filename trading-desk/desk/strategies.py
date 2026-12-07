"""Deterministic intraday setups.

Strategies only *propose* trades. Each returns Signals at a bar close with an
entry reference, a stop and a target; the brief, the risk manager and the
optional ticket gate decide whether anything is actually sent.
"""

from __future__ import annotations

from .config import StrategyConfig
from .indicators import SymbolState
from .models import LONG, SHORT, Bar, Signal

ORB = "orb"
VWAP_PULLBACK = "vwap_pullback"
SETUPS = (ORB, VWAP_PULLBACK)


def _clamp_stop_distance(distance: float, atr: float | None, cfg: StrategyConfig) -> float:
    if not atr or atr <= 0:
        return distance
    return min(max(distance, cfg.min_stop_atr * atr), cfg.max_stop_atr * atr)


def _features(st: SymbolState, bar: Bar) -> dict:
    atr = st.atr or 0.0
    vwap = st.vwap or bar.close
    return {
        "vwap": round(vwap, 4),
        "atr": round(atr, 4),
        "rvol": round(st.rvol, 2) if st.rvol is not None else None,
        "dist_from_vwap_atr": round((bar.close - vwap) / atr, 2) if atr > 0 else 0.0,
        "gap_pct": round(st.gap_pct, 2) if st.gap_pct is not None else None,
        "or_high": st.or_high,
        "or_low": st.or_low,
    }


class OpeningRangeBreakout:
    """First close outside the opening range, with volume, on the VWAP side."""

    name = ORB

    def __init__(self, cfg: StrategyConfig):
        self.cfg = cfg

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        cfg = self.cfg
        if not st.or_done or len(st.bars) <= st.or_bars:
            return []
        close_time = bar.end(st.tf_minutes)
        if close_time.time() > cfg.orb_last_entry:
            return []
        avg_vol = st.avg_bar_volume(exclude_last=True)
        if not avg_vol or bar.volume < cfg.orb_volume_mult * avg_vol:
            return []
        vwap = st.vwap or bar.close
        or_mid = (st.or_high + st.or_low) / 2.0
        signals: list[Signal] = []
        if bar.close > st.or_high and bar.close > vwap and not st.flags.get("orb_long"):
            st.flags["orb_long"] = True
            dist = _clamp_stop_distance(bar.close - or_mid, st.atr, cfg)
            signals.append(
                Signal(
                    symbol=st.symbol,
                    side=LONG,
                    setup=ORB,
                    ts=close_time,
                    entry=bar.close,
                    stop=bar.close - dist,
                    target=bar.close + cfg.orb_r_multiple * dist,
                    reason=f"closed above {cfg.orb_minutes}m opening range high {st.or_high:.2f} "
                    f"on {bar.volume / avg_vol:.1f}x average bar volume, above VWAP",
                    features=_features(st, bar),
                )
            )
        if bar.close < st.or_low and bar.close < vwap and not st.flags.get("orb_short"):
            st.flags["orb_short"] = True
            dist = _clamp_stop_distance(or_mid - bar.close, st.atr, cfg)
            signals.append(
                Signal(
                    symbol=st.symbol,
                    side=SHORT,
                    setup=ORB,
                    ts=close_time,
                    entry=bar.close,
                    stop=bar.close + dist,
                    target=bar.close - cfg.orb_r_multiple * dist,
                    reason=f"closed below {cfg.orb_minutes}m opening range low {st.or_low:.2f} "
                    f"on {bar.volume / avg_vol:.1f}x average bar volume, below VWAP",
                    features=_features(st, bar),
                )
            )
        return signals


class VwapPullback:
    """Trend continuation: pullback into VWAP/EMA20 that resolves with the trend."""

    name = VWAP_PULLBACK
    LOOKBACK = 3
    SLOPE_BARS = 6

    def __init__(self, cfg: StrategyConfig):
        self.cfg = cfg

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        cfg = self.cfg
        n = len(st.bars)
        if n < max(self.SLOPE_BARS + 1, 8) or st.vwap is None or st.ema9 is None or st.ema20 is None:
            return []
        close_time = bar.end(st.tf_minutes)
        if not (cfg.vwap_first_entry <= close_time.time() <= cfg.vwap_last_entry):
            return []
        atr = st.atr or 0.0
        if atr <= 0:
            return []
        prev = st.bars[-2]
        recent = st.bars[-self.LOOKBACK :]
        vwap_then = st.vwap_hist[-1 - self.SLOPE_BARS]
        signals: list[Signal] = []

        def cooled(side: str) -> bool:
            last_idx = st.flags.get(f"vwap_{side}_last")
            count = st.flags.get(f"vwap_{side}_count", 0)
            return count < cfg.vwap_max_per_side and (last_idx is None or n - last_idx >= cfg.vwap_cooloff_bars)

        def mark(side: str) -> None:
            st.flags[f"vwap_{side}_last"] = n
            st.flags[f"vwap_{side}_count"] = st.flags.get(f"vwap_{side}_count", 0) + 1

        zone_tol = 0.25 * atr
        # Long: uptrend, dipped into the VWAP/EMA20 zone, closed back up through EMA9.
        if st.ema9 > st.ema20 and bar.close > st.vwap and st.vwap > vwap_then and cooled(LONG):
            zone = max(st.vwap, st.ema20)
            pull_low = min(b.low for b in recent)
            if pull_low <= zone + zone_tol and bar.close > bar.open and bar.close > st.ema9 and bar.close > prev.high:
                mark(LONG)
                dist = _clamp_stop_distance(bar.close - (pull_low - 0.1 * atr), atr, cfg)
                signals.append(
                    Signal(
                        symbol=st.symbol,
                        side=LONG,
                        setup=VWAP_PULLBACK,
                        ts=close_time,
                        entry=bar.close,
                        stop=bar.close - dist,
                        target=bar.close + cfg.vwap_r_multiple * dist,
                        reason=f"uptrend above rising VWAP {st.vwap:.2f}; pullback to {pull_low:.2f} "
                        f"held the VWAP/EMA20 zone and closed back above EMA9",
                        features=_features(st, bar),
                    )
                )
        # Short: mirror image.
        if st.ema9 < st.ema20 and bar.close < st.vwap and st.vwap < vwap_then and cooled(SHORT):
            zone = min(st.vwap, st.ema20)
            pull_high = max(b.high for b in recent)
            if pull_high >= zone - zone_tol and bar.close < bar.open and bar.close < st.ema9 and bar.close < prev.low:
                mark(SHORT)
                dist = _clamp_stop_distance((pull_high + 0.1 * atr) - bar.close, atr, cfg)
                signals.append(
                    Signal(
                        symbol=st.symbol,
                        side=SHORT,
                        setup=VWAP_PULLBACK,
                        ts=close_time,
                        entry=bar.close,
                        stop=bar.close + dist,
                        target=bar.close - cfg.vwap_r_multiple * dist,
                        reason=f"downtrend below falling VWAP {st.vwap:.2f}; bounce to {pull_high:.2f} "
                        f"failed at the VWAP/EMA20 zone and closed back below EMA9",
                        features=_features(st, bar),
                    )
                )
        return signals


def build_strategies(cfg: StrategyConfig) -> list:
    out = []
    if cfg.orb_enabled:
        out.append(OpeningRangeBreakout(cfg))
    if cfg.vwap_enabled:
        out.append(VwapPullback(cfg))
    if cfg.experimental:
        from .playbook import REGISTRY

        for name, params in cfg.experimental.items():
            if name not in REGISTRY:
                raise ValueError(f"unknown experimental strategy '{name}'. Known: {', '.join(sorted(REGISTRY))}")
            out.append(REGISTRY[name](cfg, params))
    return out


__all__ = ["ORB", "VWAP_PULLBACK", "SETUPS", "OpeningRangeBreakout", "VwapPullback", "build_strategies"]
