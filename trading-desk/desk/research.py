"""Runs the six research seats and turns their output into a Brief.

Pipeline (morning):
  1 Market Scanner  -> watchlist + regime
  2 Catalyst Analyst -> why each name is moving, graded
  3 Sentiment Tracker -> crowd read
  4 Setup Analyst   -> bias + allowed setups per name
  5 Risk Manager    -> approve / reduce / veto per name
  6 Desk Lead       -> the brief

Every seat's raw output is saved under the workspace so a run can be audited.
Model output is treated as untrusted: every field is clamped, the Lead cannot
overturn a Risk Manager veto, and size multipliers can only shrink a position.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .brief import Brief, choice, clamp
from .config import DeskConfig, RiskConfig
from .llm.base import LLMClient, LLMError
from .models import Signal
from .strategies import SETUPS
from .templates import BotTemplate, load_rules, load_templates, system_prompt, user_prompt


@dataclass(slots=True)
class GateResult:
    approved: bool
    size_multiplier: float
    reason: str


def _symbol_rows(items, universe: set[str]) -> list[dict]:
    """Keep well-formed dict rows whose symbol is in the universe, de-duplicated."""
    rows, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol", "")).strip().upper()
        if symbol in universe and symbol not in seen:
            seen.add(symbol)
            rows.append({**item, "symbol": symbol})
    return rows


class ResearchDesk:
    def __init__(
        self,
        llm: LLMClient,
        cfg: DeskConfig,
        risk_cfg: RiskConfig,
        *,
        templates: dict[str, BotTemplate] | None = None,
        rules: str | None = None,
        workspace: Path | None = None,
    ):
        self.llm = llm
        self.cfg = cfg
        self.risk_cfg = risk_cfg
        self.templates = templates or load_templates(cfg.templates_dir)
        self.rules = rules if rules is not None else load_rules(cfg.templates_dir)
        self.workspace = workspace
        self.calls = 0

    # ---- one seat, one skill ----------------------------------------------
    def run_seat(self, seat_id: str, skill: str, context: dict, *, day: str | None = None, save_as: str | None = None) -> dict:
        tpl = self.templates[seat_id]
        if skill not in tpl.skills:
            raise KeyError(f"{seat_id} has no skill '{skill}'")
        payload = json.dumps(context, indent=1, default=str)
        self.calls += 1
        out = self.llm.complete_json(
            system_prompt(tpl, self.rules), user_prompt(tpl, skill, payload), seat=seat_id, skill=skill, context=context
        )
        if not isinstance(out, dict):
            raise LLMError(f"{seat_id}/{skill} did not return a JSON object")
        if self.workspace is not None and day and save_as:
            folder = self.workspace / day
            folder.mkdir(parents=True, exist_ok=True)
            (folder / save_as).write_text(json.dumps(out, indent=2, default=str) + "\n")
        return out

    # ---- morning pipeline --------------------------------------------------
    def morning(self, day: str, universe: list[dict]) -> Brief:
        """Build the day's brief from per-symbol context rows. Never raises."""
        symbols = [u["symbol"] for u in universe]
        try:
            brief = self._morning(day, universe)
        except Exception as exc:  # any failure in a seat fails closed (or to rules) by policy
            if self.cfg.on_failure == "rules_only":
                brief = Brief.rules_only(day, symbols, note=f"Research desk failed ({exc}); rules-only fallback.")
            else:
                brief = Brief.stand_down(day, f"research desk failed: {exc}")
        self._save(day, "brief.json", json.dumps(brief.to_dict(), indent=2) + "\n")
        self._save(day, "brief.md", brief.to_markdown())
        return brief

    def _save(self, day: str, name: str, text: str) -> None:
        if self.workspace is None:
            return
        folder = self.workspace / day
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)

    def _morning(self, day: str, universe: list[dict]) -> Brief:
        by_symbol = {u["symbol"]: u for u in universe}
        names = set(by_symbol)
        limits = {
            "min_price": self.risk_cfg.min_price,
            "min_avg_dollar_volume": self.risk_cfg.min_avg_dollar_volume,
            "risk_per_trade_pct": self.risk_cfg.risk_per_trade_pct,
            "max_daily_loss_pct": self.risk_cfg.max_daily_loss_pct,
            "max_trades_per_day": self.risk_cfg.max_trades_per_day,
            "allow_short": self.risk_cfg.allow_short,
        }

        # 1. Market Scanner
        scan = self.run_seat(
            "market-scanner",
            "premarket-scan",
            {"date": day, "max_names": self.cfg.watchlist_size, "universe": [self._strip_news(u) for u in universe]},
            day=day,
            save_as="01-scan.json",
        )
        regime = scan.get("regime") if isinstance(scan.get("regime"), dict) else {}
        watch = _symbol_rows(scan.get("watchlist"), names)[: self.cfg.watchlist_size]
        if not watch:
            return Brief(day=day, regime=str(regime.get("label", "unknown")), summary="Scanner found nothing in play.",
                         no_trade_day=True, source=f"desk:{self.llm.name}")
        # Merge the scanner's picks with our own numbers so later seats see ground truth.
        watchlist = []
        for row in watch:
            base = by_symbol[row["symbol"]]
            watchlist.append(
                {
                    **self._strip_news(base),
                    "score": clamp(row.get("score"), 0, 100, 50.0),
                    "why": str(row.get("why", ""))[:300],
                }
            )
        wl_names = {w["symbol"] for w in watchlist}

        # 2. Catalyst Analyst
        cat_out = self.run_seat(
            "catalyst-analyst",
            "catalyst-sweep",
            {"date": day, "watchlist": [{**w, "news": by_symbol[w["symbol"]].get("news", [])} for w in watchlist]},
            day=day,
            save_as="02-catalysts.json",
        )
        catalysts = [
            {
                "symbol": c["symbol"],
                "type": str(c.get("type", "unknown"))[:40],
                "grade": choice(c.get("grade"), ("a", "b", "c", "d"), "c").upper(),
                "direction": choice(c.get("direction"), ("long", "short", "neutral"), "neutral"),
                "summary": str(c.get("summary", ""))[:400],
                "risk_flags": [str(f)[:80] for f in (c.get("risk_flags") or [])][:6],
                "sources": [str(s)[:200] for s in (c.get("sources") or [])][:6],
            }
            for c in _symbol_rows(cat_out.get("catalysts"), wl_names)
        ]

        # 3. Sentiment Tracker
        sent_out = self.run_seat(
            "sentiment-tracker", "sentiment-read", {"date": day, "watchlist": watchlist, "catalysts": catalysts},
            day=day, save_as="03-sentiment.json",
        )
        sentiment = [
            {
                "symbol": s["symbol"],
                "score": clamp(s.get("score"), -1, 1, 0.0),
                "crowding": choice(s.get("crowding"), ("low", "medium", "high"), "medium"),
                "bias": choice(s.get("bias"), ("long", "short", "neutral"), "neutral"),
                "notes": str(s.get("notes", ""))[:300],
            }
            for s in _symbol_rows(sent_out.get("sentiment"), wl_names)
        ]

        # 4. Setup Analyst
        plan_out = self.run_seat(
            "setup-analyst",
            "plan-setups",
            {"date": day, "regime": regime, "watchlist": watchlist, "catalysts": catalysts, "sentiment": sentiment,
             "setups_available": list(SETUPS)},
            day=day,
            save_as="04-plans.json",
        )
        plans = []
        for p in _symbol_rows(plan_out.get("plans"), wl_names):
            setups = [s for s in (p.get("allowed_setups") or []) if s in SETUPS]
            bias = choice(p.get("bias"), ("long", "short", "both", "avoid"), "avoid")
            plans.append(
                {
                    "symbol": p["symbol"],
                    "bias": bias if setups else "avoid",
                    "allowed_setups": setups,
                    "key_levels": p.get("key_levels") if isinstance(p.get("key_levels"), dict) else {},
                    "invalidation": str(p.get("invalidation", ""))[:200],
                    "notes": str(p.get("notes", ""))[:300],
                }
            )

        # 5. Risk Manager
        review_out = self.run_seat(
            "risk-manager",
            "review-plans",
            {"date": day, "limits": limits, "regime": regime, "watchlist": watchlist, "catalysts": catalysts,
             "sentiment": sentiment, "plans": plans},
            day=day,
            save_as="05-risk.json",
        )
        reviews = []
        for r in _symbol_rows(review_out.get("reviews"), wl_names):
            verdict = choice(r.get("verdict"), ("approve", "reduce", "veto"), "veto")
            mult = 0.0 if verdict == "veto" else clamp(r.get("size_multiplier"), 0.0, 1.0, 0.5)
            reviews.append(
                {
                    "symbol": r["symbol"],
                    "verdict": verdict,
                    "size_multiplier": mult,
                    "reasons": [str(x)[:160] for x in (r.get("reasons") or [])][:6],
                }
            )
        desk_note = review_out.get("desk") if isinstance(review_out.get("desk"), dict) else {}
        risk_stand_down = bool(desk_note.get("stand_down", False))

        # 6. Desk Lead
        lead_out = self.run_seat(
            "desk-lead",
            "morning-brief",
            {"date": day, "regime": regime, "watchlist": watchlist, "catalysts": catalysts, "sentiment": sentiment,
             "plans": plans, "reviews": reviews, "desk": desk_note},
            day=day,
            save_as="06-lead.json",
        )
        brief = Brief.from_dict(lead_out, day=day, universe=sorted(wl_names), source=f"desk:{self.llm.name}")
        brief.day = day

        # Code-level guarantees the Lead cannot talk its way around.
        plan_by = {p["symbol"]: p for p in plans}
        review_by = {r["symbol"]: r for r in reviews}
        for symbol, call in list(brief.tickers.items()):
            review = review_by.get(symbol)
            plan = plan_by.get(symbol)
            if review is None or plan is None:
                del brief.tickers[symbol]  # never reviewed by risk or never planned: not tradable
                continue
            if review["verdict"] == "veto" or plan["bias"] == "avoid":
                call.bias, call.size_multiplier = "avoid", 0.0
            elif plan["bias"] in ("long", "short"):
                # The Lead may narrow the planned direction, never flip or widen it.
                if call.bias == "both":
                    call.bias = plan["bias"]
                elif call.bias != plan["bias"]:
                    call.bias, call.size_multiplier = "avoid", 0.0
            call.size_multiplier = min(call.size_multiplier, review["size_multiplier"])
            call.allowed_setups = tuple(s for s in call.allowed_setups if s in plan["allowed_setups"])
            if not call.allowed_setups:
                call.bias, call.size_multiplier = "avoid", 0.0
        if risk_stand_down:
            brief.no_trade_day = True
            brief.summary = (brief.summary + " Risk Manager called a desk-level stand-down.").strip()
        if not any(c.bias != "avoid" for c in brief.tickers.values()):
            brief.no_trade_day = True
        return brief

    @staticmethod
    def _strip_news(row: dict) -> dict:
        return {k: v for k, v in row.items() if k != "news"}

    # ---- intraday ticket gate ---------------------------------------------
    def gate(self, signal: Signal, snapshot: dict, brief: Brief, *, qty: int, risk_dollars: float, day_state: dict) -> GateResult:
        """Risk Manager's last look at one ticket. Can approve, shrink or veto."""
        call = brief.tickers.get(signal.symbol)
        context = {
            "ticket": {**signal.to_dict(), "qty": qty, "risk_dollars": round(risk_dollars, 2),
                       "reward_risk": round(signal.reward_risk, 2)},
            "market": snapshot,
            "brief_call": call.to_dict() if call else None,
            "day_state": day_state,
        }
        try:
            out = self.run_seat("risk-manager", "gate-ticket", context)
        except Exception as exc:  # includes malformed or hostile model output
            if self.cfg.on_failure == "rules_only":
                return GateResult(True, 1.0, f"gate unavailable ({exc}); rules-only fallback")
            return GateResult(False, 0.0, f"gate unavailable ({exc}); standing down")
        verdict = choice(out.get("verdict"), ("approve", "reduce", "veto"), "veto")
        reason = str(out.get("reason", ""))[:300]
        if verdict == "veto":
            return GateResult(False, 0.0, reason or "vetoed at the gate")
        default = 1.0 if verdict == "approve" else 0.5
        mult = clamp(out.get("size_multiplier"), 0.0, 1.0, default)
        if mult <= 0:
            return GateResult(False, 0.0, reason or "gate sized the ticket to zero")
        return GateResult(True, mult, reason or verdict)

    # ---- close review ------------------------------------------------------
    def close_review(self, day: str, trades: list[dict], decisions: list[dict], stats: dict, brief: Brief | None) -> dict | None:
        """Desk Lead's end-of-day review; lessons are appended to desk memory."""
        rejected = [d for d in decisions if not d.get("approved")]
        context = {
            "date": day,
            "stats": stats,
            "trades": trades,
            "rejections_by_reason": _count_by(rejected, "reason"),
            "brief": brief.to_dict()["brief"] if brief else None,
        }
        try:
            out = self.run_seat("desk-lead", "close-review", context, day=day, save_as="07-review.json")
        except Exception:
            return None
        review = out.get("review") if isinstance(out.get("review"), dict) else None
        if review and self.workspace is not None:
            lessons = [str(x)[:300] for x in (review.get("lessons") or [])][:8]
            if lessons:
                memory = self.workspace / "memory"
                memory.mkdir(parents=True, exist_ok=True)
                with (memory / "lessons.md").open("a") as fh:
                    fh.write(f"\n## {day}\n" + "".join(f"- {x}\n" for x in lessons))
        return review


def _count_by(rows: list[dict], key: str) -> dict:
    counts: dict[str, int] = {}
    for row in rows:
        value = str(row.get(key, ""))
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1])[:12])
