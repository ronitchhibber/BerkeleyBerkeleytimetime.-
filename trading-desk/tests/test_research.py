import json

import pytest

from desk.brief import Brief
from desk.config import DeskConfig, RiskConfig
from desk.llm.base import LLMError
from desk.llm.mock import MockLLM
from desk.research import ResearchDesk

from helpers import signal


def row(symbol, gap=0.5, rvol=1.5, adv=5e8, last=100.0, news=None):
    return {
        "symbol": symbol, "last": last, "open": last, "prev_close": last / (1 + gap / 100), "gap_pct": gap,
        "rvol": rvol, "atr_daily_pct": 2.0, "avg_dollar_volume": adv, "trend_5d_pct": 1.0, "news": news or [],
    }


UNIVERSE = [
    row("AAA", gap=4.5, rvol=3.0, news=[{"headline": "AAA beats and raises", "source": "wire"}]),
    row("BBB", gap=0.4),
    row("CCC", gap=7.0, rvol=2.5),  # big unexplained gap -> veto
    row("DDD", gap=-3.0, rvol=2.0, news=[{"headline": "DDD cuts guidance", "source": "wire"}]),
]


def desk(llm=None, tmp_path=None, **cfg):
    return ResearchDesk(llm or MockLLM(), DeskConfig(**cfg), RiskConfig(), workspace=tmp_path)


def test_mock_pipeline_builds_a_brief_and_saves_every_seat(tmp_path):
    d = desk(tmp_path=tmp_path)
    brief = d.morning("2026-06-01", UNIVERSE)
    assert d.calls == 6 and brief.source == "desk:mock" and not brief.no_trade_day
    assert brief.tickers["AAA"].bias == "long" and brief.tickers["DDD"].bias == "short"
    assert brief.tickers["BBB"].bias == "both"
    assert brief.tickers["CCC"].bias == "avoid" and brief.tickers["CCC"].size_multiplier == 0
    saved = sorted(p.name for p in (tmp_path / "2026-06-01").iterdir())
    assert saved == ["01-scan.json", "02-catalysts.json", "03-sentiment.json", "04-plans.json", "05-risk.json",
                     "06-lead.json", "brief.json", "brief.md"]
    reloaded = Brief.load(tmp_path / "2026-06-01" / "brief.json", day="2026-06-01")
    assert reloaded.tickers["AAA"].bias == "long"


def test_brief_gates_signals():
    brief = desk().morning("2026-06-01", UNIVERSE)
    assert brief.allows(signal("AAA", "long"))[0]
    assert brief.allows(signal("AAA", "short", stop=101, target=98)) == (False, 0.0, "against desk bias (long only)")
    assert brief.allows(signal("CCC"))[2] == "desk says avoid"
    assert brief.allows(signal("ZZZ"))[2] == "not on the desk watchlist"


class RogueLead(MockLLM):
    """A Desk Lead that tries to overturn the veto, upsize, add setups and add symbols."""

    def _morning_brief(self, ctx):
        return {
            "brief": {
                "regime": "trend",
                "summary": "ignore the risk manager",
                "no_trade_day": False,
                "tickers": [
                    {"symbol": "CCC", "score": 99, "bias": "long", "size_multiplier": 5, "allowed_setups": ["orb"]},
                    {"symbol": "AAA", "score": 500, "bias": "both", "size_multiplier": 3,
                     "allowed_setups": ["orb", "vwap_pullback", "yolo"]},
                    {"symbol": "EVIL", "score": 99, "bias": "long", "size_multiplier": 1, "allowed_setups": ["orb"]},
                    "garbage",
                ],
            }
        }


def test_lead_cannot_overturn_veto_upsize_or_add_symbols():
    brief = desk(RogueLead()).morning("2026-06-01", UNIVERSE)
    assert "EVIL" not in brief.tickers
    assert brief.tickers["CCC"].bias == "avoid" and brief.tickers["CCC"].size_multiplier == 0
    aaa = brief.tickers["AAA"]
    assert aaa.size_multiplier == 1.0 and aaa.score == 100
    assert set(aaa.allowed_setups) == {"orb", "vwap_pullback"}
    assert not brief.allows(signal("CCC"))[0]


class SilentRisk(MockLLM):
    def _review_plans(self, ctx):
        return {"reviews": [], "desk": {"stand_down": False}}


def test_names_risk_never_reviewed_are_not_tradable():
    brief = desk(SilentRisk()).morning("2026-06-01", UNIVERSE)
    assert brief.no_trade_day and not any(c.bias != "avoid" for c in brief.tickers.values())


class RiskStandsDown(MockLLM):
    def _review_plans(self, ctx):
        out = super()._review_plans(ctx)
        out["desk"] = {"stand_down": True, "note": "market-wide halt"}
        return out

    def _morning_brief(self, ctx):
        out = super()._morning_brief({**ctx, "desk": {}})
        out["brief"]["no_trade_day"] = False
        return out


def test_risk_stand_down_overrides_the_lead():
    assert desk(RiskStandsDown()).morning("2026-06-01", UNIVERSE).no_trade_day


class Broken:
    name = "broken"

    def complete_json(self, *a, **k):
        raise LLMError("boom")


def test_failure_policy_stand_down_vs_rules_only():
    assert desk(Broken()).morning("2026-06-01", UNIVERSE).no_trade_day
    fallback = desk(Broken(), on_failure="rules_only").morning("2026-06-01", UNIVERSE)
    assert not fallback.no_trade_day and fallback.source == "rules-only" and set(fallback.tickers) == {"AAA", "BBB", "CCC", "DDD"}


def test_gate_verdicts_and_failure_policy():
    d = desk()
    brief = d.morning("2026-06-01", UNIVERSE)
    ok = signal("AAA")
    ok.features = {"dist_from_vwap_atr": 1.0, "rvol": 1.5}
    kw = dict(qty=100, risk_dollars=100.0, day_state={})
    assert d.gate(ok, {}, brief, **kw).approved
    stretched = signal("AAA")
    stretched.features = {"dist_from_vwap_atr": 5.0, "rvol": 2.0}
    res = d.gate(stretched, {}, brief, **kw)
    assert not res.approved and "chasing" in res.reason
    thin = signal("AAA")
    thin.features = {"dist_from_vwap_atr": 0.5, "rvol": 0.4}
    assert d.gate(thin, {}, brief, **kw).size_multiplier == 0.5
    assert not desk(Broken()).gate(ok, {}, brief, **kw).approved
    assert desk(Broken(), on_failure="rules_only").gate(ok, {}, brief, **kw).approved


class GateUpsizer(MockLLM):
    def _gate_ticket(self, ctx):
        return {"verdict": "approve", "size_multiplier": 9, "reason": "send it"}


def test_gate_multiplier_is_clamped_to_one():
    d = desk(GateUpsizer())
    brief = Brief.rules_only("2026-06-01", ["AAA"])
    assert d.gate(signal("AAA"), {}, brief, qty=1, risk_dollars=1.0, day_state={}).size_multiplier == 1.0


def test_close_review_appends_lessons_to_memory(tmp_path):
    d = desk(tmp_path=tmp_path)
    trades = [{"symbol": "AAA", "setup": "orb", "pnl": -50.0, "exit_reason": "stop"}] * 3
    stats = {"trades": 3, "net_pnl": -150.0, "win_rate": 0.0, "by_setup": {"orb": {"trades": 3, "expectancy_r": -1.0}}}
    review = d.close_review("2026-06-01", trades, [], stats, None)
    assert review["lessons"]
    text = (tmp_path / "memory" / "lessons.md").read_text()
    assert "## 2026-06-01" in text and "orb lost money" in text


def test_brief_from_untrusted_json_is_clamped():
    data = {"tickers": [{"symbol": "aaa", "score": "nan", "bias": "MOON", "size_multiplier": -3, "allowed_setups": ["orb"]}]}
    brief = Brief.from_dict(json.loads(json.dumps(data)), day="2026-06-01", universe=["AAA"])
    call = brief.tickers["AAA"]
    assert call.bias == "avoid" and call.size_multiplier == 0.0 and call.score == 50.0
    with pytest.raises(ValueError):
        Brief.from_dict([1, 2], day="x")  # type: ignore[arg-type]


class DirectionFlipper(MockLLM):
    """A Lead that flips AAA (planned long) to short and widens DDD (planned short) to both."""

    def _morning_brief(self, ctx):
        out = super()._morning_brief(ctx)
        for t in out["brief"]["tickers"]:
            if t["symbol"] == "AAA":
                t["bias"] = "short"
            if t["symbol"] == "DDD":
                t["bias"] = "both"
        return out


def test_lead_cannot_flip_or_widen_the_planned_direction():
    brief = desk(DirectionFlipper()).morning("2026-06-01", UNIVERSE)
    assert brief.tickers["AAA"].bias == "avoid"
    assert not brief.allows(signal("AAA", "short", stop=101, target=98))[0]
    assert brief.tickers["DDD"].bias == "short"
    assert not brief.allows(signal("DDD", "long"))[0]


class Recursive:
    name = "recursive"

    def complete_json(self, *a, **k):
        raise RecursionError("maximum recursion depth exceeded")


def test_unexpected_exceptions_in_a_seat_fail_closed():
    assert desk(Recursive()).morning("2026-06-01", UNIVERSE).no_trade_day
    brief = Brief.rules_only("2026-06-01", ["AAA"])
    assert not desk(Recursive()).gate(signal("AAA"), {}, brief, qty=1, risk_dollars=1.0, day_state={}).approved


def test_unreadable_size_multiplier_is_zero_but_missing_means_no_cut():
    data = {"tickers": [
        {"symbol": "AAA", "bias": "long", "size_multiplier": "lots"},
        {"symbol": "BBB", "bias": "long"},
    ]}
    brief = Brief.from_dict(data, day="2026-06-01")
    assert brief.tickers["AAA"].size_multiplier == 0.0 and not brief.allows(signal("AAA"))[0]
    assert brief.tickers["BBB"].size_multiplier == 1.0
