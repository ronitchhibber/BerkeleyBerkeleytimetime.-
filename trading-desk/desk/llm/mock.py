"""Offline rules-only brain.

Returns the same JSON shapes the real seats return, computed from the numbers
in the context. It lets the whole desk run with no keys and no network, and it
is what backtests use (a real model on historical dates would know the future).
"""

from __future__ import annotations


def _num(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class MockLLM:
    name = "mock"

    def complete_json(self, system: str, user: str, *, seat: str = "", skill: str = "", context: dict | None = None) -> dict:
        handler = getattr(self, "_" + skill.replace("-", "_"), None)
        if handler is None:
            raise ValueError(f"mock brain has no handler for skill '{skill}'")
        return handler(context or {})

    # ---- seat 1: market scanner -------------------------------------------
    def _premarket_scan(self, ctx: dict) -> dict:
        rows = []
        for u in ctx.get("universe", []):
            gap = abs(_num(u.get("gap_pct")))
            rvol = _num(u.get("rvol"), 1.0) or 1.0
            atr_pct = _num(u.get("atr_daily_pct"), 1.5)
            adv = _num(u.get("avg_dollar_volume"))
            score = (
                35.0 * min(gap, 4.0) / 4.0
                + 35.0 * min(rvol, 3.0) / 3.0
                + 15.0 * min(atr_pct / 1.5, 1.0)
                + (15.0 if adv >= 2e7 else 0.0)
            )
            rows.append(
                {
                    "symbol": u["symbol"],
                    "score": round(score, 1),
                    "gap_pct": u.get("gap_pct"),
                    "rvol": u.get("rvol"),
                    "why": f"gap {_num(u.get('gap_pct')):+.1f}%, rvol {rvol:.1f}x, daily range {atr_pct:.1f}%",
                }
            )
        rows.sort(key=lambda r: -r["score"])
        keep = [r for r in rows if r["score"] >= 30.0][: int(ctx.get("max_names", 8))]
        gaps = [abs(_num(u.get("gap_pct"))) for u in ctx.get("universe", [])]
        avg_gap = sum(gaps) / len(gaps) if gaps else 0.0
        label = "event" if avg_gap >= 1.5 else "range"
        return {
            "regime": {"label": label, "note": f"average absolute gap {avg_gap:.2f}% across the universe"},
            "watchlist": keep,
        }

    # ---- seat 2: catalyst analyst -----------------------------------------
    def _catalyst_sweep(self, ctx: dict) -> dict:
        out = []
        for w in ctx.get("watchlist", []):
            gap = _num(w.get("gap_pct"))
            news = w.get("news") or []
            if news and abs(gap) >= 2.0:
                grade = "A" if abs(gap) >= 4.0 else "B"
                direction = "long" if gap > 0 else "short"
                summary, flags, kind = news[0].get("headline", "headline present"), [], "news"
            elif abs(gap) >= 4.0:
                grade, direction, kind = "D", "neutral", "unknown"
                summary, flags = "large gap with no catalyst found in the supplied data", ["unexplained gap"]
            else:
                grade, direction, kind = "C", "neutral", "none"
                summary, flags = "no fresh catalyst in the supplied data", []
            out.append(
                {
                    "symbol": w["symbol"],
                    "type": kind,
                    "grade": grade,
                    "direction": direction,
                    "summary": summary,
                    "risk_flags": flags,
                    "sources": [n.get("source", "unknown") for n in news][:3],
                }
            )
        return {"catalysts": out}

    # ---- seat 3: sentiment tracker ----------------------------------------
    def _sentiment_read(self, ctx: dict) -> dict:
        out = []
        for w in ctx.get("watchlist", []):
            gap = _num(w.get("gap_pct"))
            trend = _num(w.get("trend_5d_pct"))
            score = max(-1.0, min(1.0, gap / 5.0 + trend / 20.0))
            crowding = "high" if abs(gap) >= 6.0 else "medium" if abs(gap) >= 3.0 else "low"
            bias = "long" if score >= 0.25 else "short" if score <= -0.25 else "neutral"
            out.append(
                {
                    "symbol": w["symbol"],
                    "score": round(score, 2),
                    "crowding": crowding,
                    "bias": bias,
                    "notes": "proxy from price action only; no social data in offline mode",
                }
            )
        return {"sentiment": out}

    # ---- seat 4: setup analyst --------------------------------------------
    def _plan_setups(self, ctx: dict) -> dict:
        catalysts = {c["symbol"]: c for c in ctx.get("catalysts", [])}
        out = []
        for w in ctx.get("watchlist", []):
            sym = w["symbol"]
            cat = catalysts.get(sym, {})
            gap = _num(w.get("gap_pct"))
            grade = cat.get("grade", "C")
            if grade in ("A", "B") and cat.get("direction") in ("long", "short"):
                bias = cat["direction"]
            elif grade == "D" and abs(gap) >= 6.0:
                bias = "avoid"
            else:
                bias = "both"
            out.append(
                {
                    "symbol": sym,
                    "bias": bias,
                    "allowed_setups": [] if bias == "avoid" else ["orb", "vwap_pullback"],
                    "key_levels": {"prev_close": w.get("prev_close"), "open": w.get("open")},
                    "invalidation": "loss of VWAP against the position",
                    "notes": f"catalyst grade {grade}",
                }
            )
        return {"plans": out}

    # ---- seat 5: risk manager ---------------------------------------------
    def _review_plans(self, ctx: dict) -> dict:
        catalysts = {c["symbol"]: c for c in ctx.get("catalysts", [])}
        sentiment = {s["symbol"]: s for s in ctx.get("sentiment", [])}
        limits = ctx.get("limits", {})
        min_adv = _num(limits.get("min_avg_dollar_volume"), 2e7)
        min_price = _num(limits.get("min_price"), 5.0)
        out = []
        for w in ctx.get("watchlist", []):
            sym = w["symbol"]
            reasons = []
            verdict, mult = "approve", 1.0
            if _num(w.get("avg_dollar_volume")) < min_adv:
                verdict, mult = "veto", 0.0
                reasons.append("average dollar volume below the desk minimum")
            if _num(w.get("last"), min_price) < min_price:
                verdict, mult = "veto", 0.0
                reasons.append("price below the desk minimum")
            cat = catalysts.get(sym, {})
            if cat.get("grade") == "D" and abs(_num(w.get("gap_pct"))) >= 6.0:
                verdict, mult = "veto", 0.0
                reasons.append("large unexplained gap")
            if verdict != "veto":
                if sentiment.get(sym, {}).get("crowding") == "high":
                    verdict, mult = "reduce", 0.5
                    reasons.append("crowded trade")
                if _num(w.get("atr_daily_pct")) > 6.0:
                    verdict, mult = "reduce", min(mult, 0.5)
                    reasons.append("daily range above 6%")
            out.append(
                {"symbol": sym, "verdict": verdict, "size_multiplier": mult, "reasons": reasons or ["within limits"]}
            )
        return {"reviews": out, "desk": {"stand_down": False, "note": "no desk-level condition tripped"}}

    def _gate_ticket(self, ctx: dict) -> dict:
        feats = (ctx.get("ticket") or {}).get("features") or {}
        dist = abs(_num(feats.get("dist_from_vwap_atr")))
        rvol = feats.get("rvol")
        if dist > 4.0:
            return {"verdict": "veto", "size_multiplier": 0.0, "reason": "extended more than 4 ATR from VWAP; chasing"}
        if rvol is not None and _num(rvol, 1.0) < 0.7:
            return {"verdict": "reduce", "size_multiplier": 0.5, "reason": "thin participation (rvol under 0.7x)"}
        return {"verdict": "approve", "size_multiplier": 1.0, "reason": "ticket within desk rules"}

    # ---- seat 6: desk lead -------------------------------------------------
    def _morning_brief(self, ctx: dict) -> dict:
        plans = {p["symbol"]: p for p in ctx.get("plans", [])}
        reviews = {r["symbol"]: r for r in ctx.get("reviews", [])}
        catalysts = {c["symbol"]: c for c in ctx.get("catalysts", [])}
        tickers = []
        for w in ctx.get("watchlist", []):
            sym = w["symbol"]
            plan, review, cat = plans.get(sym, {}), reviews.get(sym, {}), catalysts.get(sym, {})
            vetoed = review.get("verdict") == "veto"
            tickers.append(
                {
                    "symbol": sym,
                    "score": w.get("score", 50),
                    "bias": "avoid" if vetoed else plan.get("bias", "both"),
                    "size_multiplier": 0.0 if vetoed else review.get("size_multiplier", 1.0),
                    "allowed_setups": plan.get("allowed_setups", []),
                    "thesis": f"{w.get('why', '')}; catalyst {cat.get('grade', 'C')}: {cat.get('summary', 'n/a')}; "
                    f"risk: {', '.join(review.get('reasons', []))}",
                }
            )
        tradable = [t for t in tickers if t["bias"] != "avoid"]
        regime = (ctx.get("regime") or {}).get("label", "unknown")
        stand_down = bool((ctx.get("desk") or {}).get("stand_down")) or not tradable
        return {
            "brief": {
                "regime": regime,
                "summary": f"{len(tradable)} of {len(tickers)} watchlist names cleared research and risk. "
                "Offline rules-only brain: no live news or social read.",
                "no_trade_day": stand_down,
                "tickers": tickers,
            }
        }

    def _close_review(self, ctx: dict) -> dict:
        stats = ctx.get("stats") or {}
        trades = ctx.get("trades") or []
        n = int(_num(stats.get("trades")))
        lessons = []
        by_setup = stats.get("by_setup") or {}
        for setup, s in by_setup.items():
            if _num(s.get("trades")) >= 3 and _num(s.get("expectancy_r")) < 0:
                lessons.append(f"{setup} lost money today ({s['expectancy_r']:+.2f}R per trade over {s['trades']} trades)")
        stops = sum(1 for t in trades if t.get("exit_reason") == "stop")
        if n and stops / n > 0.6:
            lessons.append("most exits were stop-outs; check whether entries were late or the tape was choppy")
        if not lessons:
            lessons.append("no single pattern stood out; keep sample sizes in mind before changing rules")
        return {
            "review": {
                "summary": f"{n} trades, net {_num(stats.get('net_pnl')):+.2f}, win rate {_num(stats.get('win_rate')) * 100:.0f}%.",
                "what_worked": [t["symbol"] + " " + t["setup"] for t in trades if _num(t.get("pnl")) > 0][:5],
                "what_failed": [t["symbol"] + " " + t["setup"] for t in trades if _num(t.get("pnl")) < 0][:5],
                "lessons": lessons,
                "rule_breaches": [],
            }
        }
