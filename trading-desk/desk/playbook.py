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
                "min_stop_atr": 1.0, "max_stop_atr": 6.0,
                "symbols": None}  # trade only these tickers (the paper's result is for the index ETF); None: all

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        if p["symbols"] and st.symbol not in p["symbols"]:
            return []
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


# ---- Bear Bull Traders course --------------------------------------------------------
# Setups from the Bear Bull Traders "TradeBook" (Aug 2022) and Andrew Aziz's class decks,
# restated as rules on 5-minute bars. The course trades each of them only in a "stock in
# play"; with a fixed list of large caps the nearest stand-in is relative volume above
# 100%, which the TradeBook names for several of its setups. Where the course leaves a
# number to the trader's eye, the default here is a choice and is named in the docstring.
class Course(Experimental):
    def _in_play(self, st: SymbolState) -> bool:
        need = self.p["min_rvol"]
        return need <= 0 or (st.rvol is not None and st.rvol >= need)

    def _window(self, st: SymbolState, bar: Bar) -> bool:
        return self._t("first") <= bar.end(st.tf_minutes).time() <= self._t("last")


class Abcd(Course):
    """ABCD pattern: a trending move A to B, a pullback of 40-70% to C, then entry on the
    break of B to a new high D; stop at the low of the consolidation, target at least 2R.
    Mirrored for shorts (reverse ABCD). At most two per side a day, as Aziz does with flags.
    Our choice: the A-B leg must be at least `min_leg_atr` bar-ATRs."""

    name = "abcd"
    DEFAULTS = {"first": "09:45", "last": "15:00", "min_leg_atr": 4.0, "retrace_min": 0.4, "retrace_max": 0.7,
                "min_pull_bars": 2, "target_r": 2.0, "min_rvol": 1.0, "max_per_side": 2, "buffer_atr": 0.1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        atr, cur = st.atr or 0.0, len(st.bars) - 1
        if not self._window(st, bar) or atr <= 0 or cur < p["min_pull_bars"] + 2 or not self._in_play(st):
            return []
        out: list[Signal] = []
        for side, sign in ((LONG, 1), (SHORT, -1)):
            hi = (lambda b: b.high) if side == LONG else (lambda b: -b.low)   # extreme in the trade's direction
            lo = (lambda b: b.low) if side == LONG else (lambda b: -b.high)
            b_idx = max(range(cur), key=lambda i: (hi(st.bars[i]), i))
            if cur - b_idx - 1 < p["min_pull_bars"]:
                continue
            b_px = hi(st.bars[b_idx])
            leg = b_px - min(lo(x) for x in st.bars[: b_idx + 1])
            c_px = min(lo(x) for x in st.bars[b_idx + 1 :])
            if leg < p["min_leg_atr"] * atr or not (p["retrace_min"] <= (b_px - c_px) / leg <= p["retrace_max"]):
                continue
            if sign * bar.close <= b_px or not self._once(st, side, p["max_per_side"]):
                continue
            dist = _clamp_stop_distance(sign * bar.close - c_px + p["buffer_atr"] * atr, atr, self.cfg)
            out.append(self._signal(
                st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                f"ABCD: leg of {leg / atr:.1f} ATR, pulled back {(b_px - c_px) / leg * 100:.0f}%, now through B at {sign * b_px:.2f}",
            ))
        return out


class Orb5Vwap(Course):
    """The course's 5-minute opening range breakout: the range is the body of the first
    5-minute candle (not its wicks) and must be smaller than the daily ATR; enter on the
    first close beyond it on the same side of VWAP; the stop is the loss of VWAP. The
    course takes profit at chart levels; here the target is a fixed 2R."""

    name = "orb5_vwap"
    DEFAULTS = {"last": "10:30", "min_rvol": 1.0, "target_r": 2.0, "max_range_datr": 1.0, "buffer_atr": 0.1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        atr = st.atr or 0.0
        if len(st.bars) < 2 or bar.end(st.tf_minutes).time() > self._t("last") or atr <= 0 or st.vwap is None:
            return []
        first = st.bars[0]
        if st.flags.get("o5_done") or not st.daily_atr or first.high - first.low >= p["max_range_datr"] * st.daily_atr:
            return []
        if bar.close > max(first.open, first.close) and bar.close > st.vwap:
            side, sign = LONG, 1
        elif bar.close < min(first.open, first.close) and bar.close < st.vwap:
            side, sign = SHORT, -1
        else:
            return []
        st.flags["o5_done"] = True
        if not self._in_play(st):
            return []
        dist = _clamp_stop_distance(sign * (bar.close - st.vwap) + p["buffer_atr"] * atr, atr, self.cfg)
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"first close beyond the first 5-minute candle's body, VWAP {st.vwap:.2f} as the stop")]


class ParabolicReversal(Course):
    """Parabolic reversal: a stock stretched far from its 9 EMA on the 5-minute chart turns.
    The course enters on a new 1-minute low; on 5-minute bars that becomes the first candle
    to close against the move (below its open and the previous close). Stop beyond the
    previous candle, target the 9 EMA. Our choice: 'extended' means `ext_atr` bar-ATRs."""

    name = "parabolic_reversal"
    DEFAULTS = {"first": "09:45", "last": "15:15", "ext_atr": 3.0, "within_bars": 2, "min_rvol": 1.0,
                "buffer_atr": 0.1, "max_per_side": 1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        atr, cur = st.atr or 0.0, len(st.bars) - 1
        if atr <= 0 or st.ema9 is None or cur < 1:
            return []
        prev = st.bars[-2]
        out: list[Signal] = []
        for fade, sign, key in ((SHORT, 1, "up"), (LONG, -1, "down")):
            seen = st.flags.get(f"pr_{key}")
            turned = sign * (bar.close - bar.open) < 0 and sign * (bar.close - prev.close) < 0
            if seen is not None and cur - seen <= p["within_bars"] and turned and self._window(st, bar) and self._in_play(st):
                beyond = max(prev.high, bar.high) if fade == SHORT else min(prev.low, bar.low)
                if sign * (bar.close - st.ema9) > 0 and self._once(st, key, p["max_per_side"]):
                    out.append(self._signal(st, bar, fade, beyond + sign * p["buffer_atr"] * atr, st.ema9,
                                            f"stretched {p['ext_atr']:.0f}+ ATR from the 9 EMA and turning; target the 9 EMA {st.ema9:.2f}"))
            if sign * ((bar.high if fade == SHORT else bar.low) - st.ema9) >= p["ext_atr"] * atr:
                st.flags[f"pr_{key}"] = cur
        return out


class LightningBolt(Course):
    """Lightning bolt: price trends to VWAP and breaks through it, pulls back through VWAP
    by less than half of the move that got it there, then closes beyond VWAP again; enter
    on the second candle beyond VWAP on the continuation, stop at the pullback's turning
    point. The course's first target is the earlier swing; here it is a fixed 2R.
    Our choice: the move to VWAP must be at least `min_trend_atr` bar-ATRs."""

    name = "lightning_bolt"
    DEFAULTS = {"first": "09:40", "last": "15:00", "min_rvol": 1.0, "target_r": 2.0, "max_pull_frac": 0.5,
                "min_trend_atr": 2.0, "buffer_atr": 0.1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        atr, cur = st.atr or 0.0, len(st.bars) - 1
        if atr <= 0 or st.vwap is None or cur < 1:
            return []
        prev_close, prev_vwap = st.bars[-2].close, st.vwap_hist[-2]
        out: list[Signal] = []
        for side, sign in ((LONG, 1), (SHORT, -1)):
            s = st.flags.setdefault(f"lb_{side}", {"phase": 0})
            lo = sign * (bar.low if side == LONG else bar.high)   # this bar's worst price for the trade, signed
            c, v = sign * bar.close, sign * st.vwap
            beyond = c > v
            if s["phase"] == 0:
                if beyond and sign * prev_close <= sign * prev_vwap:
                    began = min(sign * (b.low if side == LONG else b.high) for b in st.bars)
                    s.update(phase=1, trend=v - began)
            elif s["phase"] == 1:
                if not beyond:
                    s.update(phase=2, pull=lo)
            elif s["phase"] == 2:
                s["pull"] = min(s["pull"], lo)
                if s["trend"] < p["min_trend_atr"] * atr or v - s["pull"] > p["max_pull_frac"] * s["trend"]:
                    s["phase"] = 0  # no real move into VWAP, or the pullback went too deep: start over
                elif beyond:
                    s.update(phase=3, first=c)
            elif s["phase"] == 3:
                if not beyond:
                    s.update(phase=2, pull=min(s["pull"], lo))
                elif c > s["first"]:
                    s["phase"] = 9
                    if self._window(st, bar) and self._in_play(st):
                        dist = _clamp_stop_distance(c - s["pull"] + p["buffer_atr"] * atr, atr, self.cfg)
                        out.append(self._signal(
                            st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                            f"through VWAP {st.vwap:.2f}, pulled back through it, second candle beyond it again",
                        ))
        return out


class MountainPass(Course):
    """Mountain pass: a double top at the high of the day, well above VWAP, that fails to
    make a new high and then crosses the 50 SMA of the 1-minute chart (the 10-bar average
    here); enter on the second candle down after the second top, stop above the high of
    the day, target VWAP. Mirrored for double bottoms. Our choices: how far above VWAP,
    how deep the dip between the tops and how close the second top must be."""

    name = "mountain_pass"
    DEFAULTS = {"first": "09:50", "last": "15:00", "min_rvol": 1.0, "min_ext_atr": 2.0, "min_gap_bars": 3,
                "tol_atr": 1.0, "min_dip_atr": 1.5, "buffer_atr": 0.1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        atr, cur = st.atr or 0.0, len(st.bars) - 1
        if not self._window(st, bar) or atr <= 0 or st.vwap is None or cur < p["min_gap_bars"] + 3 or cur < 10:
            return []
        sma = sum(b.close for b in st.bars[-10:]) / 10.0
        one, two = st.bars[-2], st.bars[-3]   # the candle before this one, and the second top itself
        out: list[Signal] = []
        for fade, sign in ((SHORT, 1), (LONG, -1)):
            hi = (lambda b: b.high) if fade == SHORT else (lambda b: -b.low)
            lo = (lambda b: b.low) if fade == SHORT else (lambda b: -b.high)
            prior = st.bars[: cur - 2]
            t1 = max(range(len(prior)), key=lambda i: hi(prior[i]))
            top = hi(prior[t1])
            if cur - 2 - t1 < p["min_gap_bars"] or not (top - p["tol_atr"] * atr <= hi(two) <= top):
                continue
            if min(lo(b) for b in st.bars[t1 + 1 : cur - 2]) > top - p["min_dip_atr"] * atr:
                continue
            down = lambda b: sign * (b.close - b.open) < 0   # noqa: E731
            if not (down(one) and down(bar) and sign * (bar.close - one.close) < 0 and max(hi(one), hi(bar)) <= hi(two)):
                continue
            if top - sign * st.vwap < p["min_ext_atr"] * atr or sign * (bar.close - st.vwap) <= 0 or sign * (bar.close - sma) >= 0:
                continue
            if not self._in_play(st) or not self._once(st, fade):
                continue
            out.append(self._signal(st, bar, fade, sign * top + sign * p["buffer_atr"] * atr, st.vwap,
                                    f"second top at {sign * hi(two):.2f} failed under the day's extreme {sign * top:.2f}; target VWAP {st.vwap:.2f}"))
        return out


class VwapFalseBreak(Course):
    """VWAP false breakout (about 10:00 to 12:00): after a session spent on one side of
    VWAP, a close through it that cannot hold and closes back within a few bars is faded;
    Aziz waits for the next 5-minute close as confirmation, which is the entry here. Stop
    beyond the failed push; the course targets chart levels, here a fixed 2R."""

    name = "vwap_false_break"
    DEFAULTS = {"first": "10:00", "last": "12:00", "min_rvol": 1.0, "max_bars": 3, "min_side_frac": 0.8,
                "target_r": 2.0, "buffer_atr": 0.1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        atr, cur = st.atr or 0.0, len(st.bars) - 1
        if atr <= 0 or st.vwap is None or cur < 6:
            return []
        prev, prev_vwap = st.bars[-2], st.vwap_hist[-2]
        out: list[Signal] = []
        for fade, sign, key in ((SHORT, 1, "up"), (LONG, -1, "down")):
            if st.flags.get(f"vf_{key}_done"):
                continue
            beyond = sign * (bar.close - st.vwap) > 0
            start = st.flags.get(f"vf_{key}")
            if start is None:
                if beyond and sign * (prev.close - prev_vwap) <= 0 and self._window(st, bar):
                    other = sum(sign * (b.close - v) < 0 for b, v in zip(st.bars[:-1], st.vwap_hist[:-1])) / cur
                    if other >= p["min_side_frac"]:
                        st.flags[f"vf_{key}"] = cur
                continue
            if beyond and cur - start < p["max_bars"]:
                continue
            st.flags[f"vf_{key}_done"] = True
            if beyond or not self._in_play(st):
                continue  # the break held: a trend, not a false breakout
            since = st.bars[start:]
            extreme = max(b.high for b in since) if fade == SHORT else min(b.low for b in since)
            dist = _clamp_stop_distance(sign * (extreme - bar.close) + p["buffer_atr"] * atr, atr, self.cfg)
            out.append(self._signal(st, bar, fade, bar.close + sign * dist, bar.close - sign * p["target_r"] * dist,
                                    f"close through VWAP {st.vwap:.2f} failed within {cur - start} bars"))
        return out


class VwapReversal(Course):
    """VWAP reversal at the open: a weak stock below VWAP that cannot make a new 5-minute
    low turns back toward VWAP (and the mirror for a strong one above it). Enter on a
    close above the previous candle's high, stop at the low of the day, target VWAP.
    Our choice: at least `min_dist_atr` bar-ATRs away from VWAP."""

    name = "vwap_reversal"
    DEFAULTS = {"first": "09:45", "last": "10:30", "min_rvol": 1.0, "hold_bars": 2, "min_dist_atr": 1.0,
                "buffer_atr": 0.1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        atr, cur = st.atr or 0.0, len(st.bars) - 1
        if not self._window(st, bar) or atr <= 0 or st.vwap is None or cur < p["hold_bars"] + 1:
            return []
        prev = st.bars[-2]
        out: list[Signal] = []
        for side, sign in ((LONG, 1), (SHORT, -1)):
            ext = (lambda b: b.low) if side == LONG else (lambda b: -b.high)
            worst = min(ext(b) for b in st.bars)
            if min(ext(b) for b in st.bars[-p["hold_bars"] :]) <= worst:
                continue  # still making new lows (highs)
            if sign * (st.vwap - bar.close) < p["min_dist_atr"] * atr:
                continue
            if sign * (bar.close - (prev.high if side == LONG else prev.low)) <= 0:
                continue
            if not self._in_play(st) or not self._once(st, side):
                continue
            out.append(self._signal(st, bar, side, sign * worst - sign * p["buffer_atr"] * atr, st.vwap,
                                    f"no new 5-minute {'low' if side == LONG else 'high'} for {p['hold_bars']} bars; back toward VWAP {st.vwap:.2f}"))
        return out


class RedToGreen(Course):
    """Red-to-green (and green-to-red): yesterday's close is a strong level; a stock that
    opened below it and closes above it, on the right side of VWAP, is bought. The decks
    give no stop or target; here the stop is under the last three bars and the target 2R."""

    name = "red_to_green"
    DEFAULTS = {"first": "09:35", "last": "12:00", "min_rvol": 1.0, "target_r": 2.0, "buffer_atr": 0.1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        atr, cur, level = st.atr or 0.0, len(st.bars) - 1, st.prev_close
        if not level or atr <= 0 or st.vwap is None or cur < 1:
            return []
        prev, day_open = st.bars[-2], st.bars[0].open
        out: list[Signal] = []
        for side, sign in ((LONG, 1), (SHORT, -1)):
            if st.flags.get(f"rg_{side}") or sign * (day_open - level) >= 0:
                continue
            if sign * (bar.close - level) <= 0 or sign * (prev.close - level) > 0:
                continue
            st.flags[f"rg_{side}"] = True  # the first cross only
            if not self._window(st, bar) or not self._in_play(st) or sign * (bar.close - st.vwap) <= 0:
                continue
            recent = st.bars[-3:]
            ext = min(b.low for b in recent) if side == LONG else max(b.high for b in recent)
            dist = _clamp_stop_distance(sign * (bar.close - ext) + p["buffer_atr"] * atr, atr, self.cfg)
            out.append(self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                                    f"crossed yesterday's close {level:.2f} from the {'red' if side == LONG else 'green'} side"))
        return out


class LatePeriodicity(Experimental):
    """Intraday periodicity (Heston, Korajczyk & Sadka, 2010): a stock's return in a
    given half hour is positively related to its return in the same half hour on
    earlier days, relative to other stocks, because institutions repeat their trading
    at the same time of day. Rank names by their average last-half-hour return over
    the prior `lookback_days` full sessions; at 15:30 buy the top `n` and short the
    bottom `n`, held to the close."""

    name = "late_periodicity"
    DEFAULTS = {"at": "15:30", "lookback_days": 5, "last_bars": 6, "n": 3, "min_excess_pct": 0.05,
                "stop_datr": 0.25, "target_r": 3.0}

    def __init__(self, cfg, params=None):
        super().__init__(cfg, params)
        self._hist: dict[str, list[float]] = {}
        self._seen: dict[str, object] = {}
        self._picks_at = None
        self._picks: dict[str, tuple[str, float]] = {}

    def _remember(self, st: SymbolState) -> None:
        """Record the previous session's last half hour, once, whenever this symbol is next seen."""
        prev = st.prev_session
        if not prev or self._seen.get(st.symbol) == prev[0].ts.date():
            return
        self._seen[st.symbol] = prev[0].ts.date()
        if len(prev) < 70:  # a shortened session has no 15:30-16:00 half hour
            return
        late = (prev[-1].close / prev[-self.p["last_bars"]].open - 1.0) * 100.0
        self._hist[st.symbol] = (self._hist.get(st.symbol, []) + [late])[-self.p["lookback_days"]:]

    def _rank(self, ts) -> dict[str, tuple[str, float]]:
        p = self.p
        means = {}
        for symbol, st in self.states.items():
            hist = self._hist.get(symbol, [])
            if len(hist) < p["lookback_days"] or not st.bars or st.bars[-1].ts != ts:
                continue
            means[symbol] = sum(hist) / len(hist)
        if len(means) < 2 * p["n"]:
            return {}
        centre = sum(means.values()) / len(means)
        excess = {s: m - centre for s, m in means.items()}
        ranked = sorted(excess, key=lambda s: (excess[s], s))
        picks: dict[str, tuple[str, float]] = {}
        for s in ranked[::-1][: p["n"]]:
            if excess[s] >= p["min_excess_pct"]:
                picks[s] = (LONG, excess[s])
        for s in ranked[: p["n"]]:
            if excess[s] <= -p["min_excess_pct"]:
                picks[s] = (SHORT, excess[s])
        return picks

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        self._remember(st)
        if bar.end(st.tf_minutes).time() != self._t("at") or not st.daily_atr:
            return []
        if self._picks_at != bar.ts:
            for other in self.states.values():
                self._remember(other)
            self._picks_at, self._picks = bar.ts, self._rank(bar.ts)
        pick = self._picks.get(st.symbol)
        if pick is None:
            return []
        side, excess = pick
        dist = p["stop_datr"] * st.daily_atr
        sign = 1 if side == LONG else -1
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"last half hour averaged {excess:+.2f}% vs the other names over the prior "
                             f"{p['lookback_days']} sessions; expecting the same again into the close")]


class MarketReversal(Experimental):
    """Market-level short-term reversal: after the index has a large day, liquidity
    providers are paid to take the other side and part of the move comes back the next
    session (Nagel, 2012). When the benchmark moved `min_move_pct` or more yesterday,
    close to close, trade every name against that move from 9:35 to the close.
    Unlike `daily_reversal`, which fades a name's move relative to the benchmark,
    this fades the benchmark's own move."""

    name = "market_reversal"
    DEFAULTS = {"benchmark": "SPY", "min_move_pct": 0.75, "stop_datr": 0.5, "target_r": 3.0}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        if len(st.bars) != 1 or not st.daily_atr:
            return []
        bench = self.states.get(p["benchmark"])
        if bench is None or len(bench.daily) < 2 or bench.daily[-2].close <= 0:
            return []
        market = (bench.daily[-1].close / bench.daily[-2].close - 1.0) * 100.0
        if abs(market) < p["min_move_pct"]:
            return []
        side = SHORT if market > 0 else LONG
        sign = 1 if side == LONG else -1
        dist = p["stop_datr"] * st.daily_atr
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"{p['benchmark']} moved {market:+.2f}% yesterday; fading it today")]


class RangeClose(Experimental):
    """Internal bar strength: where yesterday's close sat inside yesterday's range.
    A close near the low is short-term selling pressure that tends to lift the next
    session, and a close near the high tends to give some back (documented mainly for
    index ETFs). Buy at 9:35 after a close in the bottom `low` of the range, short
    after a close in the top (above `high`); held to the close."""

    name = "range_close"
    DEFAULTS = {"low": 0.2, "high": 0.8, "min_range_datr": 0.5, "stop_datr": 0.5, "target_r": 3.0}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        if len(st.bars) != 1 or not st.daily or not st.daily_atr:
            return []
        y = st.daily[-1]
        width = y.high - y.low
        if width <= 0 or width < p["min_range_datr"] * st.daily_atr:  # a tiny range says nothing about pressure
            return []
        strength = (y.close - y.low) / width
        if p["low"] < strength < p["high"]:
            return []
        side = LONG if strength <= p["low"] else SHORT
        sign = 1 if side == LONG else -1
        dist = p["stop_datr"] * st.daily_atr
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"yesterday closed {strength * 100:.0f}% of the way up its range; fading that today")]


class VolumeShock(Experimental):
    """High-volume premium (Gervais, Kaniel & Mingelgrin, 2001): a day of unusually
    heavy volume puts a stock in front of more investors, and it tends to rise over
    the following days whichever way it moved. Buy at 9:35 after a session whose
    volume was `vol_mult` times the average of the sessions before it; long only."""

    name = "volume_shock"
    DEFAULTS = {"vol_mult": 1.5, "lookback_days": 20, "min_days": 10, "stop_datr": 0.5, "target_r": 3.0}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        if len(st.bars) != 1 or not st.daily_atr:
            return []
        days = list(st.daily)
        before = days[-(p["lookback_days"] + 1):-1]
        if len(before) < p["min_days"]:
            return []
        usual = sum(d.volume for d in before) / len(before)
        if usual <= 0 or days[-1].volume < p["vol_mult"] * usual:
            return []
        dist = p["stop_datr"] * st.daily_atr
        return [self._signal(st, bar, LONG, bar.close - dist, bar.close + p["target_r"] * dist,
                             f"yesterday's volume was {days[-1].volume / usual:.1f}x the usual; buying the attention")]


class GapGo(Experimental):
    """Gap and go: a sizeable opening gap that is still extending after the first few
    bars, on the idea that the overnight news is not fully priced at the open. The
    other half of `gap_fade`: the same gaps, but the ones holding beyond their open
    instead of failing. Stop behind the session's extreme so far."""

    name = "gap_go"
    DEFAULTS = {"min_gap_pct": 0.75, "confirm_bars": 3, "target_r": 2.0, "buffer_atr": 0.1}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        gap, atr = st.gap_pct, st.atr or 0.0
        if len(st.bars) != p["confirm_bars"] or gap is None or atr <= 0:
            return []
        day_open = st.bars[0].open
        if gap >= p["min_gap_pct"] and bar.close > day_open:
            side, raw = LONG, bar.close - (min(b.low for b in st.bars) - p["buffer_atr"] * atr)
        elif gap <= -p["min_gap_pct"] and bar.close < day_open:
            side, raw = SHORT, (max(b.high for b in st.bars) + p["buffer_atr"] * atr) - bar.close
        else:
            return []
        dist = _clamp_stop_distance(raw, atr, self.cfg)
        sign = 1 if side == LONG else -1
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"gapped {gap:+.2f}% and is still beyond its open after {p['confirm_bars']} bars; going with it")]


class EmaCross(Experimental):
    """Moving-average crossover: the 9-bar EMA crossing the 20-bar EMA marks a change
    of intraday trend; trade with it when price is on the same side of VWAP. A
    textbook trend-following entry. One trade per side per session, 2R target."""

    name = "ema_cross"
    DEFAULTS = {"min_bars": 20, "last": "15:00", "stop_atr": 1.5, "target_r": 2.0, "vwap_filter": True}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        if st.ema9 is None or st.ema20 is None:
            return []
        now = (st.ema9 > st.ema20) - (st.ema9 < st.ema20)
        before, st.flags["ema_cross_rel"] = st.flags.get("ema_cross_rel", 0), now
        if now == 0 or before != -now:  # a cross is the fast average moving from one side to the other
            return []
        atr = st.atr or 0.0
        if len(st.bars) < p["min_bars"] or bar.end(st.tf_minutes).time() > self._t("last") or atr <= 0:
            return []
        side = LONG if now > 0 else SHORT
        if p["vwap_filter"] and (st.vwap is None or (bar.close > st.vwap) != (side == LONG)):
            return []
        if not self._once(st, side):
            return []
        dist = _clamp_stop_distance(p["stop_atr"] * atr, atr, self.cfg)
        sign = 1 if side == LONG else -1
        return [self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                             f"9 EMA crossed {'above' if side == LONG else 'below'} the 20 EMA"
                             + (" on the same side of VWAP" if p["vwap_filter"] else ""))]


class OrbRetest(Experimental):
    """Break and retest of the opening range: price closes outside the range, then dips
    back inside within a few bars. Read the dip as a retest that shakes out late
    entries, and trade with the original break from there. The opening-range version
    of `pdh_fail` with `reverse`; the same event `orb_fade` trades the other way."""

    name = "orb_retest"
    DEFAULTS = {"window_bars": 6, "last": "12:00", "buffer_atr": 0.1, "target_r": 2.0}

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        idx = len(st.bars) - 1
        atr = st.atr or 0.0
        if not st.or_done or idx < st.or_bars or atr <= 0:
            return []
        in_window = bar.end(st.tf_minutes).time() <= self._t("last")
        out: list[Signal] = []
        for side, level, key, sign in ((LONG, st.or_high, "up", 1), (SHORT, st.or_low, "down", -1)):
            if st.flags.get(f"or_{key}_done"):
                continue
            beyond = sign * (bar.close - level) > 0
            start = st.flags.get(f"or_{key}_idx")
            if start is None:
                if beyond:
                    st.flags[f"or_{key}_idx"] = idx
                continue
            if idx - start > p["window_bars"]:
                st.flags[f"or_{key}_done"] = True  # the breakout never came back; nothing to retest
                continue
            if beyond or bar.close == level:
                continue
            st.flags[f"or_{key}_done"] = True
            if not in_window:
                continue
            since = st.bars[start:]
            extreme = max(b.high for b in since) if side == LONG else min(b.low for b in since)
            dist = _clamp_stop_distance(sign * (extreme - bar.close) + p["buffer_atr"] * atr, atr, self.cfg)
            out.append(self._signal(st, bar, side, bar.close - sign * dist, bar.close + sign * p["target_r"] * dist,
                                    f"break of the opening range {'high' if side == LONG else 'low'} {level:.2f} "
                                    f"dipped back inside within {idx - start} bars; trading the break from the retest"))
        return out


class OvernightTug(Experimental):
    """Tug of war between overnight and intraday traders (Lou, Polk & Skouras, 2019):
    stocks that have been bid up overnight tend to keep rising overnight and to give
    it back during the day, because different investors trade at the open and through
    the session. Rank names by their average overnight (close-to-open) return over the
    prior `lookback_days` sessions, today's gap excluded; at 9:35 short the top `n`
    and buy the bottom `n`, held to the close."""

    name = "overnight_tug"
    DEFAULTS = {"lookback_days": 10, "min_days": 5, "n": 3, "min_excess_pct": 0.05,
                "stop_datr": 0.5, "target_r": 3.0}

    def __init__(self, cfg, params=None):
        super().__init__(cfg, params)
        self._picks_at = None
        self._picks: dict[str, tuple[str, float]] = {}

    def _rank(self, ts) -> dict[str, tuple[str, float]]:
        p = self.p
        means = {}
        for symbol, st in self.states.items():
            if not st.bars or st.bars[-1].ts != ts:
                continue
            days = list(st.daily)[-(p["lookback_days"] + 1):]
            nights = [(b.open / a.close - 1.0) * 100.0 for a, b in zip(days, days[1:]) if a.close > 0]
            if len(nights) >= p["min_days"]:
                means[symbol] = sum(nights) / len(nights)
        if len(means) < 2 * p["n"]:
            return {}
        centre = sum(means.values()) / len(means)
        excess = {s: m - centre for s, m in means.items()}
        ranked = sorted(excess, key=lambda s: (excess[s], s))
        picks: dict[str, tuple[str, float]] = {}
        for s in ranked[::-1][: p["n"]]:
            if excess[s] >= p["min_excess_pct"]:
                picks[s] = (SHORT, excess[s])
        for s in ranked[: p["n"]]:
            if excess[s] <= -p["min_excess_pct"]:
                picks[s] = (LONG, excess[s])
        return picks

    def on_bar(self, st: SymbolState, bar: Bar) -> list[Signal]:
        p = self.p
        if len(st.bars) != 1 or not st.daily_atr:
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
                             f"overnight moves averaged {excess:+.2f}% a night vs the other names over the prior "
                             f"sessions; expecting the day session to pull the other way")]


REGISTRY = {
    cls.name: cls
    for cls in (LateMomentum, NoiseBand, VwapFade, OrbFade, GapFade, OpenFade, RelStrength, PriorDayBreak, MarketAligned,
                NarrowOrb, VwapFlip, DailyReversal, OvernightCarry, PairRevert, OrbInPlay, ClimaxFade, PriorDayFail, InsideBreak, MiddayBreak,
                Abcd, Orb5Vwap, ParabolicReversal, LightningBolt, MountainPass, VwapFalseBreak, VwapReversal, RedToGreen,
                LatePeriodicity, MarketReversal, RangeClose, VolumeShock, GapGo, EmaCross, OrbRetest,
                OvernightTug)
}
