"""Settled re-score: a second, later scoring of every forward session.

The data source revises a session's 5-minute bars after the close (volumes, and
with them VWAP and the relative-volume filters; sometimes whole bars). The
forward rows in ledger.jsonl and tracks_ledger.jsonl are written about forty
minutes after the bell, so they are scored on provisional bars, and the same
session replayed a day later can take different trades.

Once the data holds a later session, each forward session is scored again on the
bars as they then stand, with the settings or the track that were locked for it,
and appended to settled.jsonl. Nothing is chosen after the fact: which settings
or track traded the day comes from the original row. The original ledgers are
never touched, and a settled row is never rewritten either.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Callable

from .config import Config
from .lab import BASELINE, FLAT, Variant, compound, read_ledger, replay, t_stat
from .models import Bar

SETTLED = "settled.jsonl"


def read_settled(lab_dir: Path) -> list[dict]:
    return read_ledger(lab_dir / SETTLED)


def _score(day_result: dict) -> dict:
    trades = day_result["trades"]
    return {
        "return_pct": round(day_result["ret"], 4),
        "trades": len(trades),
        "wins": sum(t["pnl"] > 0 for t in trades),
        "r_sum": round(sum(t["r"] for t in trades), 3),
    }


def settle(bars: list[Bar], lab_dir: Path, results: dict[str, dict], *, base: Config | None = None,
           now: datetime, log: Callable[[str], None] = lambda _m: None) -> list[dict]:
    """Append a settled row for every forward session that now has a later session after it in the data."""
    base = base or Config()
    days = sorted({b.ts.date().isoformat() for b in bars})
    ready = set(days[:-1])  # the latest session's bars may still be revised
    done = {(r["kind"], r["id"], r["day"]) for r in read_settled(lab_dir)}
    stamp = now.isoformat(timespec="seconds")
    rows: list[dict] = []

    for rec in read_ledger(lab_dir / "ledger.jsonl"):
        day, variant = rec["day"], rec["variant"]
        if rec["kind"] != "forward" or day not in ready or ("settings", variant, day) in done:
            continue
        if variant == FLAT:
            result = {"ret": 0.0, "trades": []}
        elif day in results.get(variant, {}):
            result = results[variant][day]
        else:
            continue  # those settings are no longer in the grid, or the day has left the data window
        base_day = results.get(BASELINE, {}).get(day)
        rows.append({
            "day": day, "kind": "settings", "id": variant, **_score(result),
            "baseline_return_pct": round(base_day["ret"], 4) if base_day else None,
            "recorded_return_pct": rec["return_pct"], "recorded_trades": rec["trades"],
            "recorded_baseline_return_pct": rec.get("baseline_return_pct"),
            "settled_at": stamp,
        })

    tracks_path = lab_dir / "tracks.json"
    tracks = {t["id"]: t for t in json.loads(tracks_path.read_text())} if tracks_path.exists() else {}
    pending: dict[str, list[dict]] = {}
    for rec in read_ledger(lab_dir / "tracks_ledger.jsonl"):
        if rec["day"] in ready and rec["track"] in tracks and ("track", rec["track"], rec["day"]) not in done:
            pending.setdefault(rec["track"], []).append(rec)
    for track_id, recs in pending.items():
        track = tracks[track_id]
        replayed = replay(base, Variant(track_id, track["strategy"], track["overrides"]), bars, desk=False)
        for rec in recs:
            if rec["day"] not in replayed:
                continue
            rows.append({
                "day": rec["day"], "kind": "track", "id": track_id, **_score(replayed[rec["day"]]),
                "recorded_return_pct": rec["return_pct"], "recorded_trades": rec["trades"],
                "settled_at": stamp,
            })

    if rows:
        rows.sort(key=lambda r: (r["day"], r["kind"], r["id"]))
        with (lab_dir / SETTLED).open("a") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
        log(f"settled re-score: {len(rows)} forward rows scored again on settled bars")
    return rows


def _differs(row: dict) -> bool:
    return row["trades"] != row["recorded_trades"] or abs(row["return_pct"] - row["recorded_return_pct"]) >= 0.01


def settings_summary(lab_dir: Path) -> dict | None:
    """Pre-committed settings on settled bars, next to what was recorded on the day for the same sessions."""
    rows = [r for r in read_settled(lab_dir) if r["kind"] == "settings"]
    if not rows:
        return None
    forward_days = [r["day"] for r in read_ledger(lab_dir / "ledger.jsonl") if r["kind"] == "forward"]
    settled_days = {r["day"] for r in rows}
    rets = [r["return_pct"] for r in rows]
    return {
        "days": len(rows),
        "first": rows[0]["day"], "last": rows[-1]["day"],
        "return_pct": round(compound(rets), 3),
        "t": round(t_stat(rets), 2),
        "trades": sum(r["trades"] for r in rows),
        "baseline_return_pct": round(compound([r["baseline_return_pct"] or 0.0 for r in rows]), 3),
        "recorded_return_pct": round(compound([r["recorded_return_pct"] for r in rows]), 3),
        "recorded_baseline_return_pct": round(compound([r["recorded_baseline_return_pct"] or 0.0 for r in rows]), 3),
        "recorded_trades": sum(r["recorded_trades"] for r in rows),
        "changed_days": sum(_differs(r) for r in rows),
        "pending": [d for d in forward_days if d not in settled_days],
    }


def track_summary(lab_dir: Path) -> dict[str, dict]:
    """Per track: its forward record on settled bars."""
    out: dict[str, dict] = {}
    by_track: dict[str, list[dict]] = {}
    for r in read_settled(lab_dir):
        if r["kind"] == "track":
            by_track.setdefault(r["id"], []).append(r)
    for track_id, rows in by_track.items():
        rets = [r["return_pct"] for r in rows]
        n_trades = sum(r["trades"] for r in rows)
        out[track_id] = {
            "sessions": len(rows),
            "return_pct": round(compound(rets), 3),
            "t": round(t_stat(rets), 2),
            "trades": n_trades,
            "avg_r": round(sum(r["r_sum"] for r in rows) / n_trades, 3) if n_trades else 0.0,
            "changed_days": sum(_differs(r) for r in rows),
        }
    return out


def revisions(previous: list[Bar], current: list[Bar]) -> dict | None:
    """How much the latest session of the previous fetch changed by the time of the current fetch."""
    if not previous:
        return None
    day = max(b.ts.date() for b in previous)
    old = {(b.symbol, b.ts): b for b in previous if b.ts.date() == day}
    new = {(b.symbol, b.ts): b for b in current if b.ts.date() == day}
    if not new:
        return None
    shared = sorted(old.keys() & new.keys())
    prices = lambda b: (b.open, b.high, b.low, b.close)  # noqa: E731
    old_volume = sum(old[k].volume for k in shared)
    return {
        "day": day.isoformat(),
        "bars": len(old),
        "dropped": len(old.keys() - new.keys()),
        "added": len(new.keys() - old.keys()),
        "price_changed": sum(prices(old[k]) != prices(new[k]) for k in shared),
        "volume_changed": sum(old[k].volume != new[k].volume for k in shared),
        "volume_ratio": round(sum(new[k].volume for k in shared) / old_volume, 3) if old_volume else None,
    }


def describe_revisions(r: dict) -> str:
    if not (r["dropped"] or r["added"] or r["price_changed"] or r["volume_changed"]):
        return f"Between the last two downloads the {r['bars']} bars of {r['day']} did not change."
    ratio = f" (total volume {r['volume_ratio']:.2f} times what it was)" if r["volume_ratio"] is not None else ""
    return (
        f"Between the last two downloads the bars of {r['day']} changed: of {r['bars']}, {r['volume_changed']} have a different "
        f"volume{ratio}, {r['price_changed']} a different price, {r['dropped']} were dropped and {r['added']} added."
    )
