"""Research strategies: ideas under test in the lab, not part of the default desk.

Each one proposes bracket trades exactly like the core setups (entry at the next
bar's open, fixed stop and target, flat by the close). They are switched on with
`strategy.experimental = {name: {params}}` and see other symbols through
`self.states`, which the engine fills in.
"""

from __future__ import annotations

from datetime import time

from .config import StrategyConfig, _parse_time
from .indicators import SymbolState
from .models import LONG, SHORT, Bar, Signal
from .strategies import OpeningRangeBreakout, VwapPullback, _clamp_stop_distance, _features


class Experimental:
    name = ""
    DEFAULTS: dict = {}

    def __init__(self, cfg: StrategyConfig, params: dict | None = None):
        unknown = set(params or {}) - set(self.DEFAULTS)
        if unknown:
            raise ValueError(f"{self.name}: unknown parameter(s) {sorted(unknown)}; known: {sorted(self.DEFAULTS)}")
        self.cfg = cfg
        self.p = {**self.DEFAULTS, **(params or {})}
        self.states: dict[str, SymbolState] = {}

    def _t(self, key: str) -> time:
        return _parse_time(self.p[key])

    def _signal(self, st: SymbolState, bar: Bar, side: str, stop: float, target: float, reason: str) -> Signal:
        return Signal(
            symbol=st.symbol, side=side, setup=self.name, ts=bar.end(st.tf_minutes), entry=bar.close,
            stop=stop, target=target, reason=reason, features=_features(st, bar),
        )

    def _once(self, st: SymbolState, key: str, limit: int = 1) -> bool:
        """True (and counts it) while this session's use of `key` is under `limit`."""
        flag = f"{self.name}_{key}"
        used = st.flags.get(flag, 0)
        if used >= limit:
            return False
        st.flags[flag] = used + 1
        return True


class LateMomentum(Experimental):
    """Intraday momentum: the direction of the first half hour (from the prior close)
    tends to persist into the last half hour (Gao, Han, Li & Zhou, 2018). With
    `reverse`, the opposite bet: that the morning's direction is given back, which is
    what the literature expects when dealers are long gamma (Baltussen et al., 2021)."""

    name = "late_momentum"
    DEFAULTS = {"at": "15:30", "first_bars": 6, "min_move_pct": 0.1, "stop_datr": 0.25, "confirm": False,
                "reverse": False, "basis": "morning"}  # basis "day": the whole move from the prior close to now

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        if bar.end(st.tf_minutes).time() != self._t("at") or len(st.bars) < p["first_bars"]:
            return []
        if not st.prev_close or not st.daily_atr:
            return []
        ref = bar if p["basis"] == "day" else st.bars[p["first_bars"] - 1]
        first = ref.close / st.prev_close - 1.0
        if abs(first) * 100.0 < p["min_move_pct"]:
            return []
        side = LONG if (first > 0) != p["reverse"] else SHORT
        if p["confirm"]:
            if len(st.bars) < 7:
                return []
            last_half_hour = bar.close / st.bars[-7].close - 1.0
            if last_half_hour * first <= 0:
                return []
        dist = p["stop_datr"] * st.daily_atr
        sign = 1 if side == LONG else -1
        return [
            self._signal(
                st, bar, side, bar.close - sign * dist, bar.close + sign * 3.0 * dist,
                f"{'the day so far' if p['basis'] == 'day' else 'the first half hour'} moved {first * 100:+.2f}% from the prior close; "
                + ("fading it" if p["reverse"] else "riding it") + " from here to the close",
            )
        ]


class NoiseBand(Experimental):
    """Trend following outside the 'noise area': trade with a move from the open that is
    larger than the average move by that time of day (Zarattini, Aziz & Barbon, 2024)."""

    name = "noise_band"
    DEFAULTS = {"band_mult": 1.0, "first": "10:00", "last": "15:00", "every_min": 30, "target_r": 6.0,
                "min_stop_atr": 1.0, "max_stop_atr": 6.0}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        close_time = bar.end(st.tf_minutes)
        if close_time.minute % p["every_min"] or not (self._t("first") <= close_time.time() <= self._t("last")):
            return []
        sigma = st.noise(len(st.bars) - 1)
        atr = st.atr or 0.0
        if sigma is None or atr <= 0 or st.vwap is None:
            return []
        day_open = st.bars[0].open
        anchor_hi = max(day_open, st.prev_close or day_open)
        anchor_lo = min(day_open, st.prev_close or day_open)
        upper = anchor_hi * (1.0 + p["band_mult"] * sigma)
        lower = anchor_lo * (1.0 - p["band_mult"] * sigma)
        out: list[Signal] = []
        if bar.close > upper and self._once(st, "long"):
            level = max(upper, st.vwap) if st.vwap < bar.close else upper
            dist = min(max(bar.close - level, p["min_stop_atr"] * atr), p["max_stop_atr"] * atr)
            out.append(self._signal(st, bar, LONG, bar.close - dist, bar.close + p["target_r"] * dist,
                                    f"above the noise band ({upper:.2f}); move from the open exceeds the usual {sigma * 100:.2f}%"))
        if bar.close < lower and self._once(st, "short"):
            level = min(lower, st.vwap) if st.vwap > bar.close else lower
            dist = min(max(level - bar.close, p["min_stop_atr"] * atr), p["max_stop_atr"] * atr)
            out.append(self._signal(st, bar, SHORT, bar.close + dist, bar.close - p["target_r"] * dist,
                                    f"below the noise band ({lower:.2f}); move from the open exceeds the usual {sigma * 100:.2f}%"))
        return out


class VwapFade(Experimental):
    """Mean reversion: fade a move stretched far from VWAP once a bar turns back toward it."""

    name = "vwap_fade"
    DEFAULTS = {"stretch_datr": 0.4, "first": "10:00", "last": "15:00", "min_rr": 1.0, "buffer_atr": 0.25,
                "lookback": 6, "max_per_side": 1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        close_time = bar.end(st.tf_minutes).time()
        if not (self._t("first") <= close_time <= self._t("last")) or len(st.bars) < p["lookback"] + 1:
            return []
        d_atr, atr, vwap = st.daily_atr, st.atr or 0.0, st.vwap
        if not d_atr or atr <= 0 or vwap is None:
            return []
        prev, recent = st.bars[-2], st.bars[-p["lookback"] :]
        out: list[Signal] = []
        high = max(b.high for b in recent)
        if (high - vwap) / d_atr >= p["stretch_datr"] and vwap < bar.close < bar.open and bar.close < prev.low:
            stop = high + p["buffer_atr"] * atr
            if (bar.close - vwap) >= p["min_rr"] * (stop - bar.close) and self._once(st, "short", p["max_per_side"]):
                out.append(self._signal(st, bar, SHORT, stop, vwap,
                                        f"stretched {(high - vwap) / d_atr:.2f} daily ATRs above VWAP and turning down; target VWAP {vwap:.2f}"))
        low = min(b.low for b in recent)
        if (vwap - low) / d_atr >= p["stretch_datr"] and vwap > bar.close > bar.open and bar.close > prev.high:
            stop = low - p["buffer_atr"] * atr
            if (vwap - bar.close) >= p["min_rr"] * (bar.close - stop) and self._once(st, "long", p["max_per_side"]):
                out.append(self._signal(st, bar, LONG, stop, vwap,
                                        f"stretched {(vwap - low) / d_atr:.2f} daily ATRs below VWAP and turning up; target VWAP {vwap:.2f}"))
        return out


class OrbFade(Experimental):
    """Failed breakout: price closes outside the opening range, then back inside within a
    few bars; trade toward the other side of the range."""

    name = "orb_fade"
    DEFAULTS = {"window_bars": 6, "last": "12:00", "target": "far", "min_rr": 1.0, "buffer_atr": 0.1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        idx = len(st.bars) - 1
        atr = st.atr or 0.0
        if not st.or_done or idx < st.or_bars or atr <= 0 or bar.end(st.tf_minutes).time() > self._t("last"):
            return []
        mid = (st.or_high + st.or_low) / 2.0
        out: list[Signal] = []
        for side, broke, back_inside, extreme_of, key in (
            (SHORT, bar.close > st.or_high, bar.close < st.or_high, lambda b: b.high, "up"),
            (LONG, bar.close < st.or_low, bar.close > st.or_low, lambda b: b.low, "down"),
        ):
            start = st.flags.get(f"of_{key}_idx")
            if st.flags.get(f"of_{key}_done"):
                continue
            if start is None:
                if broke:
                    st.flags[f"of_{key}_idx"] = idx
                continue
            if idx - start > p["window_bars"]:
                st.flags[f"of_{key}_done"] = True  # the breakout held; nothing to fade
                continue
            if not back_inside:
                continue
            st.flags[f"of_{key}_done"] = True
            since = st.bars[start:]
            if side == SHORT:
                stop = max(extreme_of(b) for b in since) + p["buffer_atr"] * atr
                target = st.or_low if p["target"] == "far" else mid
                ok = target < bar.close < stop and (bar.close - target) >= p["min_rr"] * (stop - bar.close)
            else:
                stop = min(extreme_of(b) for b in since) - p["buffer_atr"] * atr
                target = st.or_high if p["target"] == "far" else mid
                ok = stop < bar.close < target and (target - bar.close) >= p["min_rr"] * (bar.close - stop)
            if ok:
                out.append(self._signal(st, bar, side, stop, target,
                                        f"breakout of the opening range failed within {idx - start} bars; fading back to {target:.2f}"))
        return out


class GapFade(Experimental):
    """Gap fill: a sizeable opening gap that is already failing after the first few bars."""

    name = "gap_fade"
    DEFAULTS = {"min_gap_pct": 0.75, "confirm_bars": 3, "min_rr": 1.0, "buffer_atr": 0.1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        gap, atr, prev_close = st.gap_pct, st.atr or 0.0, st.prev_close
        if len(st.bars) != p["confirm_bars"] or gap is None or atr <= 0 or not prev_close:
            return []
        day_open = st.bars[0].open
        if gap >= p["min_gap_pct"] and bar.close < day_open:
            stop = max(b.high for b in st.bars) + p["buffer_atr"] * atr
            if prev_close < bar.close and (bar.close - prev_close) >= p["min_rr"] * (stop - bar.close):
                return [self._signal(st, bar, SHORT, stop, prev_close,
                                     f"gapped up {gap:.2f}% and is below its open after {p['confirm_bars']} bars; target the prior close")]
        if gap <= -p["min_gap_pct"] and bar.close > day_open:
            stop = min(b.low for b in st.bars) - p["buffer_atr"] * atr
            if prev_close > bar.close and (prev_close - bar.close) >= p["min_rr"] * (bar.close - stop):
                return [self._signal(st, bar, LONG, stop, prev_close,
                                     f"gapped down {gap:.2f}% and is above its open after {p['confirm_bars']} bars; target the prior close")]
        return []


class OpenFade(Experimental):
    """Opening overreaction: a first bar far larger than the usual opening move is
    partly given back as liquidity arrives; trade back toward the open."""

    name = "open_fade"
    DEFAULTS = {"bars": 1, "min_move_sigma": 1.5, "buffer_atr": 0.5, "min_rr": 1.0}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        if len(st.bars) != p["bars"]:
            return []
        sigma, atr, day_open = st.noise(p["bars"] - 1), st.atr or 0.0, st.bars[0].open
        if sigma is None or sigma <= 0 or atr <= 0:
            return []
        move = bar.close / day_open - 1.0
        if abs(move) < p["min_move_sigma"] * sigma:
            return []
        if move > 0:
            stop = max(b.high for b in st.bars) + p["buffer_atr"] * atr
            if (bar.close - day_open) >= p["min_rr"] * (stop - bar.close):
                return [self._signal(st, bar, SHORT, stop, day_open,
                                     f"opened with a {move * 100:+.2f}% bar, {abs(move) / sigma:.1f}x the usual; fading back to the open")]
        else:
            stop = min(b.low for b in st.bars) - p["buffer_atr"] * atr
            if (day_open - bar.close) >= p["min_rr"] * (bar.close - stop):
                return [self._signal(st, bar, LONG, stop, day_open,
                                     f"opened with a {move * 100:+.2f}% bar, {abs(move) / sigma:.1f}x the usual; fading back to the open")]
        return []


class RelStrength(Experimental):
    """Cross-sectional intraday momentum: mid-morning, buy the names outrunning the
    benchmark and short the laggards, in the direction the benchmark is trading.
    With `reverse`, the opposite bet (leaders give back, laggards catch up), which is
    roughly market-neutral; `basis` "prev_close" measures from yesterday's close."""

    name = "rel_strength"
    DEFAULTS = {"at": "10:30", "n": 2, "benchmark": "SPY", "market_filter": True, "stop_datr": 0.35,
                "target_r": 4.0, "min_excess_pct": 0.3, "reverse": False, "basis": "open"}

    def __init__(self, cfg, params=None):
        super().__init__(cfg, params)
        self._picks_at = None
        self._picks: dict[str, tuple[str, float]] = {}

    def _rank(self, ts) -> dict[str, tuple[str, float]]:
        p = self.p
        bench = self.states.get(p["benchmark"])
        if bench is None or not bench.bars or bench.bars[-1].ts != ts or bench.vwap is None:
            return {}
        def since(state) -> float | None:
            ref = state.prev_close if p["basis"] == "prev_close" else state.bars[0].open
            return state.bars[-1].close / ref - 1.0 if ref else None

        bench_ret = since(bench)
        if bench_ret is None:
            return {}
        excess = {}
        for symbol, st in self.states.items():
            if symbol == p["benchmark"] or not st.bars or st.bars[-1].ts != ts or since(st) is None:
                continue
            excess[symbol] = (since(st) - bench_ret) * 100.0
        ranked = sorted(excess, key=lambda s: (excess[s], s))
        market_up = bench.bars[-1].close > bench.vwap
        picks: dict[str, tuple[str, float]] = {}
        with_leaders, with_laggards = (SHORT, LONG) if p["reverse"] else (LONG, SHORT)
        if market_up or not p["market_filter"]:
            for s in ranked[::-1][: p["n"]]:
                if excess[s] >= p["min_excess_pct"]:
                    picks[s] = (with_leaders, excess[s])
        if not market_up or not p["market_filter"]:
            for s in ranked[: p["n"]]:
                if excess[s] <= -p["min_excess_pct"]:
                    picks[s] = (with_laggards, excess[s])
        return picks

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        if bar.end(st.tf_minutes).time() != self._t("at") or not st.daily_atr:
            return []
        if self._picks_at != bar.ts:
            self._picks_at, self._picks = bar.ts, self._rank(bar.ts)
        pick = self._picks.get(st.symbol)
        if pick is None:
            return []
        side, excess = pick
        dist = p["stop_datr"] * st.daily_atr
        sign = 1 if side == LONG else -1
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"{excess:+.2f}% vs {p['benchmark']} on the day; "
                             + ("fading" if p["reverse"] else "holding") + " the leader/laggard into the close")]


class PriorDayBreak(Experimental):
    """Break of yesterday's high or low on volume, on the right side of VWAP."""

    name = "pdh_break"
    DEFAULTS = {"first": "09:45", "last": "14:00", "vol_mult": 1.2, "r": 2.0}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        close_time = bar.end(st.tf_minutes).time()
        if not (self._t("first") <= close_time <= self._t("last")) or len(st.bars) < 2 or not st.daily:
            return []
        avg_vol, atr, vwap = st.avg_bar_volume(), st.atr or 0.0, st.vwap
        if not avg_vol or atr <= 0 or vwap is None or bar.volume < p["vol_mult"] * avg_vol:
            return []
        prior, prev = st.daily[-1], st.bars[-2]
        if bar.close > prior.high >= prev.close and bar.close > vwap and self._once(st, "long"):
            dist = _clamp_stop_distance(bar.close - (prior.high - 0.5 * atr), atr, self.cfg)
            return [self._signal(st, bar, LONG, bar.close - dist, bar.close + p["r"] * dist,
                                 f"closed above yesterday's high {prior.high:.2f} on {bar.volume / avg_vol:.1f}x volume")]
        if bar.close < prior.low <= prev.close and bar.close < vwap and self._once(st, "short"):
            dist = _clamp_stop_distance((prior.low + 0.5 * atr) - bar.close, atr, self.cfg)
            return [self._signal(st, bar, SHORT, bar.close + dist, bar.close - p["r"] * dist,
                                 f"closed below yesterday's low {prior.low:.2f} on {bar.volume / avg_vol:.1f}x volume")]
        return []


class MarketAligned(Experimental):
    """The two core setups, taken only in the direction the benchmark is trending."""

    name = "market_aligned"
    DEFAULTS = {"inner": ["orb", "vwap_pullback"], "benchmark": "SPY", "use_ema": True}

    def __init__(self, cfg, params=None):
        super().__init__(cfg, params)
        makers = {"orb": OpeningRangeBreakout, "vwap_pullback": VwapPullback}
        self.inner = [makers[name](cfg) for name in self.p["inner"]]

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        signals = [s for strat in self.inner for s in strat.on_bar(st, bar)]
        if not signals:
            return []
        bench = self.states.get(self.p["benchmark"])
        if bench is None or not bench.bars or bench.vwap is None or bench.ema9 is None or bench.ema20 is None:
            return []
        last = bench.bars[-1].close
        up = last > bench.vwap and (bench.ema9 > bench.ema20 or not self.p["use_ema"])
        down = last < bench.vwap and (bench.ema9 < bench.ema20 or not self.p["use_ema"])
        return [s for s in signals if (s.side == LONG and up) or (s.side == SHORT and down)]


class NarrowOrb(Experimental):
    """Compression then expansion: take the opening-range breakout only when the
    opening range is narrow for this name, where a break has room to run."""

    name = "narrow_orb"
    DEFAULTS = {"max_width_datr": 0.25}

    def __init__(self, cfg, params=None):
        super().__init__(cfg, params)
        self.inner = OpeningRangeBreakout(cfg)

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        signals = self.inner.on_bar(st, bar)
        if not signals or not st.daily_atr:
            return []
        if (st.or_high - st.or_low) > self.p["max_width_datr"] * st.daily_atr:
            return []
        return signals


class VwapFlip(Experimental):
    """Intraday change of control: after a morning spent almost entirely on one side
    of VWAP, the first close through it marks the other side taking over."""

    name = "vwap_flip"
    DEFAULTS = {"first": "11:00", "last": "14:30", "min_side_frac": 0.8, "min_bars": 18, "r": 2.0}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        close_time = bar.end(st.tf_minutes).time()
        n = len(st.bars)
        atr = st.atr or 0.0
        if not (self._t("first") <= close_time <= self._t("last")) or n <= p["min_bars"] or atr <= 0 or st.vwap is None:
            return []
        prior = list(zip(st.bars[:-1], st.vwap_hist[:-1]))
        below = sum(b.close < v for b, v in prior) / len(prior)
        above = sum(b.close > v for b, v in prior) / len(prior)
        prev, prev_vwap = prior[-1]
        recent = st.bars[-3:]
        if below >= p["min_side_frac"] and prev.close <= prev_vwap and bar.close > st.vwap and self._once(st, "long"):
            dist = _clamp_stop_distance(bar.close - (min(b.low for b in recent) - 0.1 * atr), atr, self.cfg)
            return [self._signal(st, bar, LONG, bar.close - dist, bar.close + p["r"] * dist,
                                 f"first close above VWAP after {below * 100:.0f}% of the session below it")]
        if above >= p["min_side_frac"] and prev.close >= prev_vwap and bar.close < st.vwap and self._once(st, "short"):
            dist = _clamp_stop_distance((max(b.high for b in recent) + 0.1 * atr) - bar.close, atr, self.cfg)
            return [self._signal(st, bar, SHORT, bar.close + dist, bar.close - p["r"] * dist,
                                 f"first close below VWAP after {above * 100:.0f}% of the session above it")]
        return []


class DailyReversal(Experimental):
    """Short-term reversal: a name that beat or trailed the benchmark by a wide margin
    yesterday tends to give some back the next session; trade that intraday."""

    name = "daily_reversal"
    DEFAULTS = {"min_move_pct": 2.0, "benchmark": "SPY", "stop_datr": 0.5, "target_r": 3.0,
                "include_gap": False,  # True: measure up to today's open, so the overnight gap counts too
                "lookback_days": 1}  # sessions the move is measured over

    def _yesterday(self, state: SymbolState) -> float | None:
        back = self.p["lookback_days"] + 1
        if len(state.daily) < back or state.daily[-back].close <= 0:
            return None
        base = state.daily[-back].close
        if self.p["include_gap"]:
            if not state.bars:
                return None
            return (state.bars[0].open / base - 1.0) * 100.0
        return (state.daily[-1].close / base - 1.0) * 100.0

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        if len(st.bars) != 1 or st.symbol == p["benchmark"] or not st.daily_atr:
            return []
        bench = self.states.get(p["benchmark"])
        own, market = self._yesterday(st), self._yesterday(bench) if bench is not None else None
        if own is None or market is None:
            return []
        excess = own - market
        if abs(excess) < p["min_move_pct"]:
            return []
        side = SHORT if excess > 0 else LONG
        sign = 1 if side == LONG else -1
        dist = p["stop_datr"] * st.daily_atr
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"{excess:+.2f}% vs {p['benchmark']} "
                             + (f"over the last {p['lookback_days']} session(s)" + (" and the overnight gap" if p["include_gap"] else ""))
                             + "; fading it today")]


class OvernightCarry(Experimental):
    """Closing flow carries over: the direction of yesterday's last half hour (where
    institutions finish their orders) continues the next morning."""

    name = "overnight_carry"
    DEFAULTS = {"last_bars": 6, "min_move_pct": 0.15, "stop_datr": 0.5, "target_r": 3.0, "reverse": False}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        prev = st.prev_session
        if len(st.bars) != 1 or len(prev) < 70 or not st.daily_atr:  # skip after a shortened session
            return []
        late = (prev[-1].close / prev[-p["last_bars"]].open - 1.0) * 100.0
        if abs(late) < p["min_move_pct"]:
            return []
        side = LONG if (late > 0) != p["reverse"] else SHORT
        sign = 1 if side == LONG else -1
        dist = p["stop_datr"] * st.daily_atr
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"yesterday's last half hour moved {late:+.2f}%; "
                             + ("fading" if p["reverse"] else "following") + " it today")]


class PairRevert(Experimental):
    """Pairs: close substitutes that have pulled apart intraday converge again
    (Gatev, Goetzmann & Rouwenhorst, 2006). Short the leader, buy the laggard."""

    name = "pair_revert"
    DEFAULTS = {"pairs": [["NVDA", "AMD"], ["GOOGL", "META"], ["MSFT", "AAPL"], ["SPY", "QQQ"]],
                "min_spread_pct": 1.0, "first": "10:30", "last": "14:30", "every_min": 30,
                "stop_datr": 0.35, "target_r": 2.0}

    def __init__(self, cfg, params=None):
        super().__init__(cfg, params)
        self.partner = {}
        for a, b in self.p["pairs"]:
            self.partner[a], self.partner[b] = b, a

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        close_time = bar.end(st.tf_minutes)
        other = self.states.get(self.partner.get(st.symbol, ""))
        if other is None or close_time.minute % p["every_min"] or not (self._t("first") <= close_time.time() <= self._t("last")):
            return []
        if not other.bars or other.bars[-1].ts != bar.ts or not st.prev_close or not other.prev_close or not st.daily_atr:
            return []
        spread = ((bar.close / st.prev_close) - (other.bars[-1].close / other.prev_close)) * 100.0
        if abs(spread) < p["min_spread_pct"] or not self._once(st, "leg"):
            return []
        side = SHORT if spread > 0 else LONG
        sign = 1 if side == LONG else -1
        dist = p["stop_datr"] * st.daily_atr
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"{spread:+.2f}% vs {other.symbol} on the day; betting the pair converges")]


class OrbInPlay(Experimental):
    """Stocks in play: take the opening-range breakout only when the name is trading
    well above its usual volume for the time of day (Zarattini & Aziz, 2023)."""

    name = "orb_in_play"
    DEFAULTS = {"min_rvol": 1.5}

    def __init__(self, cfg, params=None):
        super().__init__(cfg, params)
        self.inner = OpeningRangeBreakout(cfg)

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        signals = self.inner.on_bar(st, bar)
        if not signals or st.rvol is None or st.rvol < self.p["min_rvol"]:
            return []
        return signals


class ClimaxFade(Experimental):
    """Exhaustion: a wide bar on a volume spike, closing at its extreme and already far
    from VWAP, is forced selling or buying; fade it back toward VWAP."""

    name = "climax_fade"
    DEFAULTS = {"vol_mult": 2.5, "range_atr": 2.0, "min_move_datr": 0.3, "first": "09:45", "last": "15:15",
                "buffer_atr": 0.25, "min_rr": 1.0, "max_per_side": 1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        close_time = bar.end(st.tf_minutes).time()
        if not (self._t("first") <= close_time <= self._t("last")):
            return []
        usual = st.typical_bar_volume(len(st.bars) - 1)
        atr, d_atr, vwap = st.atr or 0.0, st.daily_atr, st.vwap
        if not usual or atr <= 0 or not d_atr or vwap is None:
            return []
        spread = bar.high - bar.low
        if bar.volume < p["vol_mult"] * usual or spread < p["range_atr"] * atr or spread <= 0:
            return []
        where = (bar.close - bar.low) / spread  # 0 = closed on the low, 1 = on the high
        if where <= 0.25 and (vwap - bar.close) / d_atr >= p["min_move_datr"]:
            stop = bar.low - p["buffer_atr"] * atr
            if (vwap - bar.close) >= p["min_rr"] * (bar.close - stop) and self._once(st, "long", p["max_per_side"]):
                return [self._signal(st, bar, LONG, stop, vwap,
                                     f"selling climax: {bar.volume / usual:.1f}x usual volume, {spread / atr:.1f} ATR bar closing on its low; target VWAP")]
        if where >= 0.75 and (bar.close - vwap) / d_atr >= p["min_move_datr"]:
            stop = bar.high + p["buffer_atr"] * atr
            if (bar.close - vwap) >= p["min_rr"] * (stop - bar.close) and self._once(st, "short", p["max_per_side"]):
                return [self._signal(st, bar, SHORT, stop, vwap,
                                     f"buying climax: {bar.volume / usual:.1f}x usual volume, {spread / atr:.1f} ATR bar closing on its high; target VWAP")]
        return []


class PriorDayFail(Experimental):
    """Failed break of yesterday's high or low: price closes beyond the level, then back
    inside within a few bars, leaving the breakout's buyers (or sellers) trapped; trade
    back into yesterday's range. With `reverse`, the opposite reading of the same event:
    the dip back inside is a retest, and the break resumes (same stop distance, other way)."""

    name = "pdh_fail"
    DEFAULTS = {"first": "09:35", "last": "15:00", "window_bars": 6, "buffer_atr": 0.1, "target_r": 2.0,
                "reverse": False}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        atr = st.atr or 0.0
        if not st.daily or atr <= 0:
            return []
        idx = len(st.bars) - 1
        prior, day_open = st.daily[-1], st.bars[0].open
        in_window = self._t("first") <= bar.end(st.tf_minutes).time() <= self._t("last")
        out: list[Signal] = []
        for fade, level, key, sign in ((SHORT, prior.high, "up", 1), (LONG, prior.low, "down", -1)):
            if st.flags.get(f"pf_{key}_done") or sign * (day_open - level) > 0:
                continue  # already used today, or the session opened beyond the level (a gap, not a break)
            beyond = sign * (bar.close - level) > 0
            start = st.flags.get(f"pf_{key}_idx")
            if start is None:
                if beyond:
                    st.flags[f"pf_{key}_idx"] = idx
                continue
            if idx - start > p["window_bars"]:
                st.flags[f"pf_{key}_done"] = True  # the break held; nothing to fade
                continue
            if beyond or bar.close == level:
                continue
            st.flags[f"pf_{key}_done"] = True
            if not in_window:
                continue
            since = st.bars[start:]
            extreme = max(b.high for b in since) if fade == SHORT else min(b.low for b in since)
            dist = _clamp_stop_distance(sign * (extreme - bar.close) + p["buffer_atr"] * atr, atr, self.cfg)
            what = f"break of yesterday's {'high' if fade == SHORT else 'low'} {level:.2f} came back inside within {idx - start} bars; "
            if p["reverse"]:
                side, sign, what = (LONG if fade == SHORT else SHORT), -sign, what + "treating it as a retest and trading the break"
            else:
                side, what = fade, what + "fading back into yesterday's range"
            out.append(self._signal(st, bar, side, bar.close + sign * dist, bar.close - sign * p["target_r"] * dist, what))
        return out


class InsideBreak(Experimental):
    """Volatility contraction, then expansion: after an inside day (yesterday's range sat
    within the day before's), trade the first close beyond yesterday's high or low
    (Crabel's narrow-range/inside-day breakout)."""

    name = "inside_break"
    DEFAULTS = {"first": "09:45", "last": "14:00", "target_r": 2.0}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        atr = st.atr or 0.0
        if not (self._t("first") <= bar.end(st.tf_minutes).time() <= self._t("last")) or len(st.daily) < 2 or atr <= 0:
            return []
        y, before = st.daily[-1], st.daily[-2]
        if st.flags.get("ib_done") or not (y.high <= before.high and y.low >= before.low):
            return []
        if not (y.low <= st.bars[0].open <= y.high):
            return []  # opened outside yesterday's range: a gap, not a break
        if bar.close > y.high:
            side, sign, level = LONG, 1, y.high
        elif bar.close < y.low:
            side, sign, level = SHORT, -1, y.low
        else:
            return []
        st.flags["ib_done"] = True
        dist = _clamp_stop_distance(sign * (bar.close - level) + 0.5 * atr, atr, self.cfg)
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"inside day yesterday ({y.low:.2f}-{y.high:.2f}); first close beyond {level:.2f}")]


class MiddayBreak(Experimental):
    """Afternoon break of the lunch-hour range: volume thins out around midday and comes
    back in the afternoon, so the first close outside the midday range is traded as the
    start of the afternoon move."""

    name = "midday_break"
    DEFAULTS = {"range_start": "11:30", "range_end": "13:30", "last": "15:00", "target_r": 2.0}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        end, atr = bar.end(st.tf_minutes).time(), st.atr or 0.0
        if end <= self._t("range_end") or end > self._t("last") or atr <= 0 or st.flags.get("mb_done"):
            return []
        window = [b for b in st.bars
                  if b.ts.time() >= self._t("range_start") and b.end(st.tf_minutes).time() <= self._t("range_end")]
        if len(window) < 12:
            return []
        hi, lo = max(b.high for b in window), min(b.low for b in window)
        if bar.close > hi:
            side, sign = LONG, 1
        elif bar.close < lo:
            side, sign = SHORT, -1
        else:
            return []
        st.flags["mb_done"] = True
        dist = _clamp_stop_distance(sign * (bar.close - (hi + lo) / 2.0), atr, self.cfg)
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"first close outside the midday range {lo:.2f}-{hi:.2f}")]


REGISTRY = {
    cls.name: cls
    for cls in (LateMomentum, NoiseBand, VwapFade, OrbFade, GapFade, OpenFade, RelStrength, PriorDayBreak, MarketAligned,
                NarrowOrb, VwapFlip, DailyReversal, OvernightCarry, PairRevert, OrbInPlay, ClimaxFade, PriorDayFail, InsideBreak, MiddayBreak)
}
