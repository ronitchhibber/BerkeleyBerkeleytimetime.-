"""The lab: test on recent real sessions, re-tune, and keep an honest forward record.

Each run:
  1. replays every settings variant over the available sessions (same engine,
     simulated fills),
  2. scores yesterday's pre-committed settings on the session that just closed
     (the forward test) and appends the result to an append-only ledger,
  3. re-selects settings from the trailing window and locks them for the next
     session.

A day's settings are always chosen from sessions before it. The ledger marks a
day `forward` when the settings were written down before that session existed,
and `walkforward` when they were reconstructed afterwards under the same rule.

The data source revises a session's bars after the close, so a forward row is
scored on provisional bars. `desk/settle.py` scores each forward session a second
time once a later session exists, into a separate append-only file.
"""

from __future__ import annotations

import copy
import json
import random
from dataclasses import dataclass
from datetime import datetime
from math import sqrt
from pathlib import Path
from statistics import fmean, stdev
from typing import Callable

from .broker.paper import PaperBroker
from .config import Config, _apply, validate
from .engine import Engine
from .journal import Journal
from .llm.base import make_llm
from .models import ET, Bar
from .research import ResearchDesk

FLAT = "flat"  # stand aside: nothing looked worth trading
BASELINE = "both-both-2R-or15"


@dataclass(frozen=True)
class Variant:
    id: str
    label: str
    overrides: dict


def build_grid() -> list[Variant]:
    """A deliberately small grid: every extra variant makes a lucky winner more likely."""
    setups = {"both": (True, True, "ORB + VWAP pullback"), "orb": (True, False, "ORB only"), "vwap": (False, True, "VWAP pullback only")}
    sides = {"both": (True, True, "long and short"), "long": (True, False, "long only"), "short": (False, True, "short only")}
    grid: list[Variant] = []
    for s_key, (orb, vwap, s_label) in setups.items():
        for d_key, (longs, shorts, d_label) in sides.items():
            for r in (1.5, 2.0, 3.0):
                for or_min in (15, 30) if orb else (15,):
                    r_text = f"{r:g}R"
                    vid = f"{s_key}-{d_key}-{r_text}" + (f"-or{or_min}" if orb else "")
                    label = f"{s_label}, {d_label}, {r_text} target" + (f", {or_min}-min opening range" if orb else "")
                    grid.append(
                        Variant(
                            vid,
                            label,
                            {
                                "strategy": {
                                    "orb_enabled": orb, "vwap_enabled": vwap, "orb_minutes": or_min,
                                    "orb_r_multiple": r, "vwap_r_multiple": r,
                                },
                                "risk": {"allow_long": longs, "allow_short": shorts},
                            },
                        )
                    )
    return grid


def variant_config(base: Config, variant: Variant) -> Config:
    cfg = copy.deepcopy(base)
    _apply(cfg, variant.overrides)
    validate(cfg)
    return cfg


# ---- replay ------------------------------------------------------------------
def replay(base: Config, variant: Variant, bars: list[Bar], *, desk: bool = True) -> dict:
    """Run one variant over the bars; return per-day results keyed by ISO date.

    `desk=False` skips the research seats (rules-only brief: every symbol, every setup).
    """
    cfg = variant_config(base, variant)
    desk = ResearchDesk(make_llm("mock"), cfg.desk, cfg.risk, workspace=None) if desk else None
    journal = Journal()
    engine = Engine(cfg, PaperBroker(cfg.broker, cfg.strategy.timeframe_minutes), desk=desk, journal=journal)
    engine.run(bars)
    days: dict[str, dict] = {}
    prev = cfg.broker.starting_cash
    for day, equity in journal.daily_equity:
        days[day] = {"ret": (equity / prev - 1.0) * 100.0 if prev else 0.0, "trades": []}
        prev = equity
    for t in journal.trades:
        days[t.exit_ts.date().isoformat()]["trades"].append(
            {"symbol": t.symbol, "setup": t.setup, "side": t.side, "r": round(t.r_multiple, 3), "pnl": round(t.pnl, 2),
             "exit": t.exit_reason}
        )
    return days


_POOL: dict = {}


def _pool_init(base: Config, bars: list[Bar]) -> None:
    _POOL["base"], _POOL["bars"] = base, bars


def _pool_run(variant: Variant) -> tuple[str, dict]:
    return variant.id, replay(_POOL["base"], variant, _POOL["bars"])


def replay_all(base: Config, grid: list[Variant], bars: list[Bar], *, workers: int = 1) -> dict[str, dict]:
    if workers > 1:
        from concurrent.futures import ProcessPoolExecutor

        with ProcessPoolExecutor(max_workers=workers, initializer=_pool_init, initargs=(base, bars)) as pool:
            return dict(pool.map(_pool_run, grid))
    return {v.id: replay(base, v, bars) for v in grid}


# ---- statistics ---------------------------------------------------------------
def t_stat(values: list[float]) -> float:
    """Mean over its standard error: how many standard errors the average is from zero."""
    if len(values) < 3:
        return 0.0
    sd = stdev(values)
    return fmean(values) / (sd / sqrt(len(values))) if sd > 0 else 0.0


def compound(returns_pct: list[float]) -> float:
    total = 1.0
    for r in returns_pct:
        total *= 1.0 + r / 100.0
    return (total - 1.0) * 100.0


def max_drawdown(returns_pct: list[float]) -> float:
    equity = peak = 1.0
    worst = 0.0
    for r in returns_pct:
        equity *= 1.0 + r / 100.0
        peak = max(peak, equity)
        worst = max(worst, (peak - equity) / peak)
    return worst * 100.0


def bootstrap_range(returns_pct: list[float], *, draws: int = 2000, seed: int = 11) -> tuple[float, float]:
    """5th-95th percentile of total return when the same days are resampled with replacement."""
    if len(returns_pct) < 5:
        return (0.0, 0.0)
    rng = random.Random(seed)
    n = len(returns_pct)
    totals = sorted(compound([returns_pct[rng.randrange(n)] for _ in range(n)]) for _ in range(draws))
    return totals[int(0.05 * draws)], totals[int(0.95 * draws) - 1]


def summarize(returns_pct: list[float], trades: list[dict]) -> dict:
    wins = [t for t in trades if t["pnl"] > 0]
    lo, hi = bootstrap_range(returns_pct)
    return {
        "days": len(returns_pct),
        "return_pct": round(compound(returns_pct), 3),
        "t": round(t_stat(returns_pct), 2),
        "range_5_95": [round(lo, 2), round(hi, 2)],
        "up_days": sum(r > 0 for r in returns_pct),
        "down_days": sum(r < 0 for r in returns_pct),
        "best_day_pct": round(max(returns_pct), 2) if returns_pct else 0.0,
        "worst_day_pct": round(min(returns_pct), 2) if returns_pct else 0.0,
        "max_drawdown_pct": round(max_drawdown(returns_pct), 2),
        "trades": len(trades),
        "win_rate": round(len(wins) / len(trades), 3) if trades else 0.0,
        "expectancy_r": round(fmean(t["r"] for t in trades), 3) if trades else 0.0,
    }


def _breakdown(trades: list[dict], key: str) -> dict:
    out = {}
    for name in sorted({t[key] for t in trades}):
        group = [t for t in trades if t[key] == name]
        out[name] = {
            "trades": len(group),
            "win_rate": round(sum(t["pnl"] > 0 for t in group) / len(group), 3),
            "expectancy_r": round(fmean(t["r"] for t in group), 3),
            "pnl": round(sum(t["pnl"] for t in group), 2),
        }
    return out


# ---- selection ----------------------------------------------------------------
def select(
    results: dict[str, dict], train_days: list[str], *, incumbent: str | None = None, margin: float = 0.5
) -> tuple[str, dict[str, float]]:
    """Pick tomorrow's settings from `train_days` only.

    Score = t-statistic of daily returns over the window. The incumbent keeps its
    seat unless a challenger beats it by `margin`, and if the pick has not made
    money over the window the desk stands aside (FLAT).
    """
    scores = {vid: t_stat([days[d]["ret"] for d in train_days if d in days]) for vid, days in results.items()}
    best = max(scores, key=lambda vid: (scores[vid], vid))
    pick = best
    if incumbent in scores and scores[best] - scores[incumbent] < margin:
        pick = incumbent
    if scores[pick] <= 0:
        pick = FLAT
    return pick, scores


def walk_forward(results: dict[str, dict], days: list[str], train: int, *, start_incumbent: str | None = None) -> list[dict]:
    """For each day after the first `train`, select on the prior `train` days, then score that day."""
    out, incumbent = [], start_incumbent
    for i in range(train, len(days)):
        pick, scores = select(results, days[i - train : i], incumbent=incumbent)
        out.append({"day": days[i], "variant": pick, "train_score": round(scores.get(pick, 0.0), 2)})
        incumbent = pick if pick != FLAT else incumbent
    return out


def persistence(results: dict[str, dict], days: list[str], train: int) -> dict:
    """Does the recent past predict the next day? Next-day return of the top vs bottom third by trailing score."""
    top, bottom = [], []
    third = max(1, len(results) // 3)
    for i in range(train, len(days)):
        _, scores = select(results, days[i - train : i])
        ranked = sorted(scores, key=lambda vid: scores[vid], reverse=True)
        top.append(fmean(results[v][days[i]]["ret"] for v in ranked[:third]))
        bottom.append(fmean(results[v][days[i]]["ret"] for v in ranked[-third:]))
    spread = [a - b for a, b in zip(top, bottom)]
    return {
        "days": len(spread),
        "top_third_avg_day_pct": round(fmean(top), 4) if top else 0.0,
        "bottom_third_avg_day_pct": round(fmean(bottom), 4) if bottom else 0.0,
        "spread_t": round(t_stat(spread), 2),
    }


def _day_result(results: dict[str, dict], variant: str, day: str) -> dict:
    if variant == FLAT:
        return {"ret": 0.0, "trades": []}
    return results[variant][day]


# ---- ledger -------------------------------------------------------------------
def read_ledger(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _ledger_row(results: dict[str, dict], day: str, variant: str, kind: str, train_score: float, labels: dict) -> dict:
    res = _day_result(results, variant, day)
    trades = res["trades"]
    return {
        "day": day,
        "kind": kind,
        "variant": variant,
        "label": labels.get(variant, "stand aside"),
        "train_score": train_score,
        "return_pct": round(res["ret"], 4),
        "trades": len(trades),
        "wins": sum(t["pnl"] > 0 for t in trades),
        "r_sum": round(sum(t["r"] for t in trades), 3),
        "baseline_return_pct": round(results[BASELINE][day]["ret"], 4) if BASELINE in results else None,
    }


def _pre_committed(champion: dict | None, prior_session: str, day: str) -> bool:
    """True when the champion was chosen from data up to `prior_session` and written down before `day` opened."""
    if not champion or champion.get("locked_after") != prior_session:
        return False
    try:
        locked_at = datetime.fromisoformat(champion["locked_at"])
    except (KeyError, ValueError):
        return False
    session_open = datetime.fromisoformat(f"{day}T09:30:00").replace(tzinfo=ET)
    if locked_at.tzinfo is None:
        locked_at = locked_at.replace(tzinfo=ET)
    return locked_at < session_open


# ---- the daily run ------------------------------------------------------------
def run_lab(
    bars: list[Bar],
    lab_dir: Path,
    *,
    base: Config | None = None,
    grid: list[Variant] | None = None,
    train: int = 20,
    window: int = 30,
    workers: int = 1,
    now: datetime | None = None,
    source: str = "",
    log: Callable[[str], None] = lambda _m: None,
    revision: dict | None = None,
) -> dict:
    base = base or Config()
    grid = grid or build_grid()
    labels = {v.id: v.label for v in grid}
    lab_dir.mkdir(parents=True, exist_ok=True)
    all_days = sorted({b.ts.date().isoformat() for b in bars})
    days = all_days[base.strategy.warmup_days :]  # sessions the bot could actually trade
    if len(days) <= train:
        raise ValueError(f"need more than {train} tradable sessions, have {len(days)}")

    log(f"replaying {len(grid)} variants over {len(days)} sessions ({days[0]} to {days[-1]})")
    results = replay_all(base, grid, bars, workers=workers)

    # 1. Forward test: score sessions that closed since the last run.
    ledger_path, champion_path = lab_dir / "ledger.jsonl", lab_dir / "champion.json"
    ledger = read_ledger(ledger_path)
    champion = json.loads(champion_path.read_text()) if champion_path.exists() else None
    stored = champion
    done = {row["day"] for row in ledger}
    incumbent = next((r["variant"] for r in reversed(ledger) if r["variant"] != FLAT), None)
    new_rows = []
    for i in range(train, len(days)):
        day = days[i]
        if day in done or (ledger and day < ledger[-1]["day"]):
            continue
        if _pre_committed(champion, days[i - 1], day) and (champion["variant"] == FLAT or champion["variant"] in results):
            pick, kind, score = champion["variant"], "forward", champion.get("train_score", 0.0)
        else:
            pick, scores = select(results, days[i - train : i], incumbent=incumbent)
            kind, score = "walkforward", round(scores.get(pick, 0.0), 2)
        row = _ledger_row(results, day, pick, kind, score, labels)
        new_rows.append(row)
        ledger.append(row)
        incumbent = pick if pick != FLAT else incumbent
        champion = None  # only valid for the session right after it was locked
    if new_rows:
        with ledger_path.open("a") as fh:
            for row in new_rows:
                fh.write(json.dumps(row) + "\n")

    # 2. Re-tune: lock settings for the next session from the trailing window.
    train_days = days[-train:]
    pick, scores = select(results, train_days, incumbent=incumbent)
    previous = next((r["variant"] for r in reversed(ledger)), None)
    champion = {
        "variant": pick,
        "label": labels.get(pick, "stand aside"),
        "overrides": next((v.overrides for v in grid if v.id == pick), {}),
        "train_score": round(scores.get(pick, 0.0), 2),
        "train_window": [train_days[0], train_days[-1]],
        "locked_after": days[-1],
        "locked_at": (now or datetime.now().astimezone()).isoformat(timespec="seconds"),
        "changed_from": previous if previous != pick else None,
    }
    if stored and stored.get("locked_after") == champion["locked_after"] and stored.get("variant") == pick:
        champion["locked_at"] = stored.get("locked_at", champion["locked_at"])  # a re-run does not re-date the lock
    champion_path.write_text(json.dumps(champion, indent=2) + "\n")

    # 3. Report.
    recent = days[-window:]
    wf = [r for r in walk_forward(results, days, train) if r["day"] in recent]

    def series(variant_for_day: Callable[[str], str], day_list: list[str]) -> dict:
        rets = [_day_result(results, variant_for_day(d), d)["ret"] for d in day_list]
        trades = [t for d in day_list for t in _day_result(results, variant_for_day(d), d)["trades"]]
        return {**summarize(rets, trades), "by_setup": _breakdown(trades, "setup"), "by_side": _breakdown(trades, "side")}

    wf_pick = {r["day"]: r["variant"] for r in wf}
    wf_days = [d for d in recent if d in wf_pick]
    hindsight = max(results, key=lambda vid: compound([results[vid][d]["ret"] for d in recent]))
    board = sorted(
        ({"variant": vid, "label": labels[vid], "score": round(scores[vid], 2),
          "return_pct": round(compound([results[vid][d]["ret"] for d in train_days]), 2),
          "trades": sum(len(results[vid][d]["trades"]) for d in train_days)} for vid in results),
        key=lambda row: row["score"], reverse=True,
    )
    forward_rows = [r for r in ledger if r["kind"] == "forward"]
    summary = {
        "generated_at": champion["locked_at"],
        "source": source,
        "sessions": {"first": all_days[0], "last": all_days[-1], "tradable": len(days), "window": len(recent)},
        "variants": len(grid),
        "train_days": train,
        "baseline": series(lambda d: BASELINE, recent) if BASELINE in results else None,
        "baseline_same_days": series(lambda d: BASELINE, wf_days) if BASELINE in results else None,
        "adaptive": series(lambda d: wf_pick[d], wf_days),
        "adaptive_switches": sum(1 for a, b in zip(wf, wf[1:]) if a["variant"] != b["variant"]),
        "adaptive_flat_days": sum(1 for r in wf if r["variant"] == FLAT),
        "hindsight": {"variant": hindsight, "label": labels[hindsight], **series(lambda d: hindsight, recent)},
        "persistence": persistence(results, days, train),
        "champion": champion,
        "leaderboard": board,
        "forward": {
            "days": len(forward_rows),
            **summarize([r["return_pct"] for r in forward_rows], []),
            "trades": sum(r["trades"] for r in forward_rows),
            "baseline_return_pct": round(compound([r["baseline_return_pct"] or 0.0 for r in forward_rows]), 3),
        },
        "new_rows": new_rows,
        "ledger_tail": ledger[-15:],
        "ledger_days": len(ledger),
    }
    from .experiments import research_summary, score_tracks
    from .settle import settings_summary, settle

    score_tracks(bars, lab_dir, base=base, now=now or datetime.now(ET), log=log)
    settle(bars, lab_dir, results, base=base, now=now or datetime.now(ET), log=log)
    summary["settled"] = settings_summary(lab_dir)
    previous_summary = lab_dir / "summary.json"
    if revision is None and previous_summary.exists():  # a re-run from the saved file keeps the last download's finding
        revision = json.loads(previous_summary.read_text()).get("revision")
    summary["revision"] = revision
    summary["research"] = research_summary(lab_dir)
    (lab_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (lab_dir / "REPORT.md").write_text(render(summary))
    return summary


# ---- report -------------------------------------------------------------------
def _noise_bar(variants: int) -> float:
    """Roughly the best t-score you expect from `variants` settings that all have zero edge."""
    from math import log

    return sqrt(2.0 * log(max(variants, 2)))


def verdict(summary: dict) -> list[str]:
    lines = []
    base, adaptive, fwd = summary["baseline"], summary["adaptive"], summary["forward"]
    bar = _noise_bar(summary["variants"])
    if base:
        if abs(base["t"]) < 2:
            lines.append(
                f"The default settings returned {base['return_pct']:+.2f}% over {base['days']} sessions (t = {base['t']:+.2f}). "
                "That is inside the range luck alone produces; it is not evidence of an edge or of the lack of one."
            )
        else:
            lines.append(
                f"The default settings returned {base['return_pct']:+.2f}% over {base['days']} sessions (t = {base['t']:+.2f}), "
                "which is unusual for pure luck. Treat it as a lead to confirm in the forward test, not a result."
            )
    same = summary.get("baseline_same_days") or base
    if adaptive["days"]:
        better = adaptive["return_pct"] - (same["return_pct"] if same else 0.0)
        lines.append(
            f"Re-tuning every night returned {adaptive['return_pct']:+.2f}% over {adaptive['days']} sessions "
            f"(t = {adaptive['t']:+.2f}), {abs(better):.2f} points {'better' if better >= 0 else 'worse'} than leaving the defaults alone "
            "on the same days."
        )
    p = summary["persistence"]
    if abs(p["spread_t"]) < 2:
        lines.append(
            f"Recent winners did not reliably keep winning: the best third of settings by trailing score beat the worst third "
            f"by {p['top_third_avg_day_pct'] - p['bottom_third_avg_day_pct']:+.3f}% a day (t = {p['spread_t']:+.2f}), which is noise. "
            "Until that changes, re-tuning mostly chases the last few weeks."
        )
    else:
        lines.append(
            f"Recent winners {'kept winning' if p['spread_t'] > 0 else 'tended to reverse'}: the best third of settings by trailing "
            f"score {'beat' if p['spread_t'] > 0 else 'trailed'} the worst third by "
            f"{abs(p['top_third_avg_day_pct'] - p['bottom_third_avg_day_pct']):.3f}% a day (t = {p['spread_t']:+.2f})."
        )
    top = summary["leaderboard"][0]
    lines.append(
        f"The best of {summary['variants']} settings over the tuning window scores t = {top['score']:+.2f}. With that many tries, "
        f"a score near {bar:.1f} is what the luckiest of them reaches with no edge at all, so only a score well above that means much."
    )
    if fwd["days"] < 20:
        lines.append(
            f"The forward test has {fwd['days']} pre-committed session{'s' if fwd['days'] != 1 else ''} so far. "
            "It needs a few dozen before it can say anything."
        )
    else:
        lines.append(
            f"Forward test: {fwd['return_pct']:+.2f}% over {fwd['days']} pre-committed sessions (t = {fwd['t']:+.2f})."
        )
    st = summary.get("settled")
    if st:
        lines.append(
            f"Scored again on settled bars, the {st['days']} pre-committed session{'s' if st['days'] != 1 else ''} to {st['last']} "
            f"returned {st['return_pct']:+.2f}% against {st['baseline_return_pct']:+.2f}% for the defaults; the rows written on the day "
            f"said {st['recorded_return_pct']:+.2f}% against {st['recorded_baseline_return_pct']:+.2f}%. Trust the settled figures."
        )
    return lines


def _stat_row(name: str, s: dict) -> str:
    return (
        f"| {name} | {s['days']} | {s['return_pct']:+.2f}% | {s['range_5_95'][0]:+.1f}% to {s['range_5_95'][1]:+.1f}% | "
        f"{s['t']:+.2f} | {s['trades']} | {s['win_rate'] * 100:.0f}% | {s['expectancy_r']:+.3f} | "
        f"{s['max_drawdown_pct']:.2f}% | {s['worst_day_pct']:+.2f}% |"
    )


def render(summary: dict) -> str:
    s = summary
    ch = s["champion"]
    lines = [
        "# Trading lab report",
        "",
        f"Generated {s['generated_at']}. Data: {s['source'] or 'n/a'}, sessions {s['sessions']['first']} to {s['sessions']['last']}. "
        "Simulated fills on real 5-minute bars; no orders were sent anywhere.",
        "",
        "## Where things stand",
        "",
    ]
    lines += [f"- {v}" for v in verdict(s)]
    lines += [
        "",
        f"## The last {s['sessions']['window']} sessions",
        "",
        "| Approach | Sessions | Return | Luck range (5-95%) | t | Trades | Win rate | Avg R | Max drawdown | Worst day |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    if s["baseline"]:
        lines.append(_stat_row("Defaults, never changed", s["baseline"]))
    lines.append(_stat_row(f"Re-tuned nightly on the prior {s['train_days']} sessions", s["adaptive"]))
    lines.append(_stat_row(f"Best in hindsight ({s['hindsight']['variant']}), not achievable", s["hindsight"]))
    lines += [
        "",
        f"The re-tuned row starts later than the others because it needs {s['train_days']} sessions of history first. "
        f"It changed settings {s['adaptive_switches']} times and stood aside on {s['adaptive_flat_days']} sessions. "
        "\"Luck range\" is where the total lands when the same days are reshuffled; a range that straddles zero means the sign is not established. "
        "t is how many standard errors the average day is from zero; below about 2 is indistinguishable from chance.",
        "",
    ]
    for title, key in (("Defaults by setup", "by_setup"), ("Defaults by side", "by_side")):
        if s["baseline"] and s["baseline"][key]:
            lines += [f"### {title}", "", "| Group | Trades | Win rate | Avg R | P&L |", "|---|---|---|---|---|"]
            for name, g in s["baseline"][key].items():
                lines.append(f"| {name} | {g['trades']} | {g['win_rate'] * 100:.0f}% | {g['expectancy_r']:+.3f} | {g['pnl']:+,.0f} |")
            lines.append("")
    lines += [
        "## Settings locked for the next session",
        "",
        f"**{ch['label']}** (`{ch['variant']}`), tuning-window score t = {ch['train_score']:+.2f} over {ch['train_window'][0]} to {ch['train_window'][1]}."
        + (f" Changed from `{ch['changed_from']}`." if ch.get("changed_from") else " Unchanged."),
        "",
        "Top and bottom of the tuning window:",
        "",
        "| Settings | Score (t) | Return | Trades |",
        "|---|---|---|---|",
    ]
    board = s["leaderboard"]
    for row in board[:5] + ([{"label": "...", "variant": "", "score": None}] if len(board) > 8 else []) + (board[-3:] if len(board) > 8 else board[5:]):
        if row["score"] is None:
            lines.append("| ... | | | |")
        else:
            lines.append(f"| {row['label']} (`{row['variant']}`) | {row['score']:+.2f} | {row['return_pct']:+.2f}% | {row['trades']} |")
    f = s["forward"]
    lines += [
        "",
        "## Forward test ledger",
        "",
        f"{s['ledger_days']} sessions recorded; {f['days']} of them pre-committed (settings locked in this repository before the session happened). "
        + (f"Pre-committed total: {f['return_pct']:+.2f}% vs {f['baseline_return_pct']:+.2f}% for the defaults." if f["days"] else ""),
        "",
        "| Session | Kind | Settings | Return | Trades | Wins | Defaults that day |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in s["ledger_tail"]:
        base_ret = f"{r['baseline_return_pct']:+.2f}%" if r.get("baseline_return_pct") is not None else "n/a"
        lines.append(
            f"| {r['day']} | {r['kind']} | `{r['variant']}` | {r['return_pct']:+.2f}% | {r['trades']} | {r['wins']} | {base_ret} |"
        )
    lines += [
        "",
        "`forward` rows are the real test. `walkforward` rows were reconstructed after the fact under the same rule "
        "(settings chosen only from earlier sessions), so they are fair but not pre-registered.",
        "",
    ]
    st = s.get("settled")
    if st:
        pending = f" Not yet settled: {', '.join(st['pending'])}." if st["pending"] else ""
        lines += [
            "### Settled re-score",
            "",
            "The data source revises a session's bars after the close, and the rows above are written about forty minutes after "
            "the bell. Each pre-committed session is therefore scored a second time, with the same locked settings, once a later "
            "session exists in the data. The second score is kept in `lab/settled.jsonl`; the rows above are never changed.",
            "",
            "| Pre-committed sessions | Re-tuned settings | Defaults | Trades |",
            "|---|---|---|---|",
            f"| {st['days']} ({st['first']} to {st['last']}), as recorded on the day | {st['recorded_return_pct']:+.2f}% | "
            f"{st['recorded_baseline_return_pct']:+.2f}% | {st['recorded_trades']} |",
            f"| The same sessions on settled bars | {st['return_pct']:+.2f}% | {st['baseline_return_pct']:+.2f}% | {st['trades']} |",
            "",
            f"{st['changed_days']} of the {st['days']} sessions came out differently on settled bars (a different trade count, or a "
            f"return at least 0.01 points away). The settled figures are the ones to trust.{pending}",
            "",
        ]
        if s.get("revision"):
            from .settle import describe_revisions

            lines += [describe_revisions(s["revision"]), ""]
    if s.get("research"):
        from .experiments import render_research

        lines += render_research(s["research"])
    return "\n".join(lines)
