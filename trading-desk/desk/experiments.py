"""Strategy research: test an idea, hold some data back, forward-test what survives.

One experiment = one strategy with one set of parameters and a written hypothesis.

  1. Design window (everything except the most recent sessions): the idea is
     replayed with every signal taken, so the result reflects the signals and
     not which three positions happened to be open.
  2. If it clears the design gate, the held-back sessions are looked at once.
  3. If those are positive too, the idea becomes a track: from then on the daily
     lab run trades it under the real hard limits and records each new session.

Every experiment is appended to lab/experiments.jsonl, pass or fail, so the count
of ideas tried (and so how lucky the best one is likely to be) stays honest.
"""

from __future__ import annotations

import json
from datetime import datetime
from math import sqrt
from pathlib import Path
from statistics import fmean
from typing import Callable

from .config import Config
from .lab import Variant, bootstrap_range, compound, replay, t_stat
from .models import ET, Bar

HOLDOUT_SESSIONS = 20
DESIGN_MIN_TRADES = 20
DESIGN_MIN_T = 1.0  # t of the daily R totals over the design window
HOLDOUT_MIN_TRADES = 8
# "Every signal taken": caps lifted so signals are measured, not the queue for three slots.
SIGNAL_MODE_RISK = {
    "max_open_positions": 10, "max_trades_per_day": 60, "max_consecutive_losses": 99,
    "max_daily_loss_pct": 10.0, "risk_per_trade_pct": 0.25,
}


def spec_overrides(strategy: str, params: dict | None, risk: dict | None = None, core: bool = False) -> dict:
    """Config overrides that run one research strategy, alone unless `core` keeps the default setups on."""
    return {
        "strategy": {"orb_enabled": core, "vwap_enabled": core, "experimental": {strategy: params or {}}},
        "risk": dict(risk or {}),
    }


def _merge(a: dict, b: dict) -> dict:
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in a.items()}
    for key, value in b.items():
        out[key] = {**out.get(key, {}), **value} if isinstance(value, dict) else value
    return out


def trade_stats(results: dict, days: list[str]) -> dict:
    """Signal-quality statistics over `days` of one replay."""
    trades = [t for d in days for t in results[d]["trades"]]
    day_r = [sum(t["r"] for t in results[d]["trades"]) for d in days]
    rs = [t["r"] for t in trades]
    return {
        "sessions": len(days),
        "trades": len(trades),
        "win_rate": round(sum(t["pnl"] > 0 for t in trades) / len(trades), 3) if trades else 0.0,
        "avg_r": round(fmean(rs), 3) if rs else 0.0,
        "total_r": round(sum(rs), 2),
        "day_t": round(t_stat(day_r), 2),
        "trade_t": round(t_stat(rs), 2),
        "by_side": {
            side: {"trades": len(g), "avg_r": round(fmean(x["r"] for x in g), 3)}
            for side in ("long", "short") if (g := [t for t in trades if t["side"] == side])
        },
    }


def traded_stats(results: dict, days: list[str]) -> dict:
    """Account-level statistics under the real hard limits."""
    rets = [results[d]["ret"] for d in days]
    trades = [t for d in days for t in results[d]["trades"]]
    lo, hi = bootstrap_range(rets)
    return {
        "sessions": len(days),
        "return_pct": round(compound(rets), 3),
        "t": round(t_stat(rets), 2),
        "range_5_95": [round(lo, 2), round(hi, 2)],
        "trades": len(trades),
        "avg_r": round(fmean(t["r"] for t in trades), 3) if trades else 0.0,
        "worst_day_pct": round(min(rets), 2) if rets else 0.0,
    }


def split_days(bars: list[Bar], warmup: int, holdout: int = HOLDOUT_SESSIONS) -> tuple[list[str], list[str]]:
    days = sorted({b.ts.date().isoformat() for b in bars})[warmup:]
    if len(days) < holdout + 15:
        raise ValueError(f"need at least {holdout + 15} tradable sessions to split, have {len(days)}")
    return days[:-holdout], days[-holdout:]


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []


def run_experiment(
    bars: list[Bar],
    lab_dir: Path,
    *,
    strategy: str,
    params: dict | None = None,
    risk: dict | None = None,
    core: bool = False,
    hypothesis: str,
    base: Config | None = None,
    now: datetime | None = None,
) -> dict:
    """Test one idea, log it, and register it as a forward-test track if it passes both gates."""
    base = base or Config()
    now = now or datetime.now(ET)
    lab_dir.mkdir(parents=True, exist_ok=True)
    log_path = lab_dir / "experiments.jsonl"
    history = read_jsonl(log_path)
    overrides = spec_overrides(strategy, params, risk, core)
    key = json.dumps(overrides, sort_keys=True)
    design, holdout = split_days(bars, base.strategy.warmup_days)
    for row in history:
        if json.dumps(row["overrides"], sort_keys=True) == key and row["holdout_window"] == [holdout[0], holdout[-1]]:
            return {**row, "duplicate": True}  # same idea, same data: the first answer stands

    exp_id = f"E{len(history) + 1:03d}"
    signal = replay(base, Variant(exp_id, strategy, _merge(overrides, {"risk": SIGNAL_MODE_RISK})), bars, desk=False)
    d = trade_stats(signal, design)
    row = {
        "id": exp_id,
        "at": now.isoformat(timespec="seconds"),
        "strategy": strategy,
        "params": params or {},
        "risk": risk or {},
        "core": core,
        "overrides": overrides,
        "hypothesis": hypothesis,
        "design_window": [design[0], design[-1]],
        "holdout_window": [holdout[0], holdout[-1]],
        "design": d,
        "holdout": None,
        "holdout_traded": None,
        "verdict": "",
        "track": None,
    }
    if d["trades"] < DESIGN_MIN_TRADES:
        row["verdict"] = f"rejected on design: only {d['trades']} trades (need {DESIGN_MIN_TRADES})"
    elif d["avg_r"] <= 0 or d["day_t"] < DESIGN_MIN_T:
        row["verdict"] = f"rejected on design: avg {d['avg_r']:+.3f}R, t {d['day_t']:+.2f} (need > 0 and t >= {DESIGN_MIN_T})"
    else:
        h = trade_stats(signal, holdout)  # the held-back sessions are read only past this point
        traded = replay(base, Variant(exp_id, strategy, overrides), bars, desk=False)
        row["holdout"] = h
        row["holdout_traded"] = traded_stats(traded, holdout)
        row["design_traded"] = traded_stats(traded, design)
        if h["trades"] < HOLDOUT_MIN_TRADES:
            row["verdict"] = f"failed holdout: only {h['trades']} trades (need {HOLDOUT_MIN_TRADES})"
        elif h["avg_r"] <= 0:
            row["verdict"] = f"failed holdout: avg {h['avg_r']:+.3f}R over {h['trades']} trades"
        else:
            row["track"] = register_track(lab_dir, exp_id, strategy, params or {}, overrides, hypothesis, now)
            row["verdict"] = f"promoted to forward test as {row['track']}"
    with log_path.open("a") as fh:
        fh.write(json.dumps(row) + "\n")
    return row


# ---- forward-test tracks --------------------------------------------------------
def read_tracks(lab_dir: Path) -> list[dict]:
    path = lab_dir / "tracks.json"
    return json.loads(path.read_text()) if path.exists() else []


def register_track(lab_dir: Path, exp_id: str, strategy: str, params: dict, overrides: dict, hypothesis: str,
                   now: datetime) -> str:
    tracks = read_tracks(lab_dir)
    track_id = f"{strategy}-{exp_id}"
    tracks.append({
        "id": track_id, "experiment": exp_id, "strategy": strategy, "params": params, "overrides": overrides,
        "hypothesis": hypothesis, "registered_at": now.isoformat(timespec="seconds"), "status": "active",
    })
    (lab_dir / "tracks.json").write_text(json.dumps(tracks, indent=2) + "\n")
    return track_id


def retire_track(lab_dir: Path, track_id: str, reason: str, now: datetime) -> None:
    """Stop forward-testing a track. Its rows stay in the ledger."""
    tracks = read_tracks(lab_dir)
    match = [t for t in tracks if t["id"] == track_id]
    if not match:
        raise ValueError(f"no track named {track_id}")
    match[0].update(status="retired", retired_at=now.isoformat(timespec="seconds"), retired_reason=reason)
    (lab_dir / "tracks.json").write_text(json.dumps(tracks, indent=2) + "\n")


def score_tracks(bars: list[Bar], lab_dir: Path, *, base: Config | None = None, now: datetime,
                 log: Callable[[str], None] = lambda _m: None) -> list[dict]:
    """Trade every active track over sessions that opened after it was registered; append new rows."""
    base = base or Config()
    tracks = [t for t in read_tracks(lab_dir) if t.get("status") == "active"]
    if not tracks:
        return []
    ledger_path = lab_dir / "tracks_ledger.jsonl"
    done = {(r["track"], r["day"]) for r in read_jsonl(ledger_path)}
    days = sorted({b.ts.date().isoformat() for b in bars})
    new_rows = []
    for track in tracks:
        registered = datetime.fromisoformat(track["registered_at"])
        fresh = [
            d for d in days
            if (track["id"], d) not in done and datetime.fromisoformat(f"{d}T09:30:00").replace(tzinfo=ET) > registered
        ]
        if not fresh:
            continue
        results = replay(base, Variant(track["id"], track["strategy"], track["overrides"]), bars, desk=False)
        for d in fresh:
            trades = results[d]["trades"]
            new_rows.append({
                "day": d, "track": track["id"], "return_pct": round(results[d]["ret"], 4), "trades": len(trades),
                "wins": sum(t["pnl"] > 0 for t in trades), "r_sum": round(sum(t["r"] for t in trades), 3),
            })
    if new_rows:
        with ledger_path.open("a") as fh:
            for row in new_rows:
                fh.write(json.dumps(row) + "\n")
        log(f"forward test: {len(new_rows)} new track-session rows")
    return new_rows


# ---- reporting ------------------------------------------------------------------
def research_summary(lab_dir: Path) -> dict | None:
    experiments = read_jsonl(lab_dir / "experiments.jsonl")
    if not experiments:
        return None
    ledger = read_jsonl(lab_dir / "tracks_ledger.jsonl")
    from .history import read_history
    from .settle import track_summary

    settled = track_summary(lab_dir)
    tracks = []
    for track in read_tracks(lab_dir):
        rows = [r for r in ledger if r["track"] == track["id"]]
        rets = [r["return_pct"] for r in rows]
        n_trades = sum(r["trades"] for r in rows)
        exp = next((e for e in experiments if e["id"] == track["experiment"]), {})
        tracks.append({
            "id": track["id"], "status": track.get("status", "active"), "registered_at": track["registered_at"],
            "hypothesis": track["hypothesis"],
            "forward_sessions": len(rows), "forward_return_pct": round(compound(rets), 3), "forward_t": round(t_stat(rets), 2),
            "forward_trades": n_trades,
            "forward_avg_r": round(sum(r["r_sum"] for r in rows) / n_trades, 3) if n_trades else 0.0,
            "design_avg_r": (exp.get("design") or {}).get("avg_r"),
            "holdout_avg_r": (exp.get("holdout") or {}).get("avg_r"),
            "settled": settled.get(track["id"]),
        })
    looked = sum(1 for e in experiments if e.get("holdout"))
    return {
        "experiments": len(experiments),
        "holdout_looks": looked,
        "promoted": sum(1 for e in experiments if e.get("track")),
        "noise_bar_t": round(sqrt(2.0 * max(0.7, __import__("math").log(max(len(experiments), 2)))), 1),
        "tracks": tracks,
        "history": read_history(lab_dir),
        "log": experiments,
    }


def render_research(r: dict) -> list[str]:
    lines = [
        "## Strategy research",
        "",
        f"{r['experiments']} ideas tested so far; {r['holdout_looks']} cleared the design gate and had the held-back sessions "
        f"looked at; {r['promoted']} were promoted to the forward test. With {r['experiments']} tries, expect the luckiest "
        f"no-edge idea to score about t = {r['noise_bar_t']} on its design window, and expect roughly half of the no-edge ideas "
        "that reach the holdout to pass it by chance. The forward rows below are what count.",
        "",
    ]
    if r["tracks"]:
        lines += [
            "### Forward test of promoted strategies",
            "",
            "| Track | Registered | Sessions | Return | t | Trades | Avg R forward | Settled: sessions, return, t, avg R | Avg R design | Avg R holdout |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for t in r["tracks"]:
            fmt = lambda x: f"{x:+.3f}" if isinstance(x, (int, float)) else "n/a"  # noqa: E731
            st = t.get("settled")
            settled = (f"{st['sessions']}, {st['return_pct']:+.2f}%, {st['t']:+.2f}, {fmt(st['avg_r']) if st['trades'] else 'n/a'}"
                       if st else "none yet")
            lines.append(
                f"| `{t['id']}`{'' if t['status'] == 'active' else ' (' + t['status'] + ')'} | {t['registered_at'][:10]} | "
                f"{t['forward_sessions']} | {t['forward_return_pct']:+.2f}% | {t['forward_t']:+.2f} | {t['forward_trades']} | "
                f"{fmt(t['forward_avg_r']) if t['forward_trades'] else 'n/a'} | {settled} | {fmt(t['design_avg_r'])} | {fmt(t['holdout_avg_r'])} |"
            )
        lines += [
            "",
            "Each track trades its own simulated account under the default hard limits, from the first session after it was registered. "
            "The first set of columns is what was written on the day, on bars the data source later revised; the settled columns score "
            "the same sessions again once a later session exists in the data (`lab/settled.jsonl`), and are the ones to trust.",
            "",
        ]
    if r.get("history"):
        from .history import render_history

        lines += render_history(r["history"])
    lines += [
        "### Experiment log",
        "",
        "| # | Strategy | Parameters | Design: trades, avg R, t | Holdout: trades, avg R | Verdict |",
        "|---|---|---|---|---|---|",
    ]
    for e in r["log"]:
        d, h = e["design"], e.get("holdout")
        params = ", ".join(f"{k}={v}" for k, v in e["params"].items()) or "defaults"
        if e.get("risk"):
            params += "; risk: " + ", ".join(f"{k}={v}" for k, v in e["risk"].items())
        hold = f"{h['trades']}, {h['avg_r']:+.3f}" if h else "not looked at"
        lines.append(
            f"| {e['id']} | {e['strategy']}{' + core' if e.get('core') else ''} | {params} | "
            f"{d['trades']}, {d['avg_r']:+.3f}, {d['day_t']:+.2f} | {hold} | {e['verdict']} |"
        )
    lines.append("")
    return lines
