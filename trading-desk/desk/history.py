"""Long-history check of a tracked signal on daily bars.

The 5-minute data covers about sixty sessions, which is too few to tell a small
edge from luck. Some tracked ideas choose their trades at the open from daily
information alone, so the choice itself can be replayed on years of daily bars:
the same selection rule with the track's own parameters, entered at the open and
closed at the close, with the simulator's slippage taken off both ends.

This checks the direction of the signal. It is not a replay of the strategy: there
is no stop or target, and the entry is the opening print, not the 9:35 one. Every
session from the first one in the 5-minute data onwards is left out, so the check
shares no session with the design window, the holdout or the forward test.

How to read it, fixed before the first run: a signal is supported only if its net
average is positive with a day-level t of 2 or more, and the sign holds in most
calendar years. Nothing is promoted or retired on this check.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from statistics import fmean

from .config import Config
from .lab import t_stat
from .playbook import REGISTRY

HISTORY = "history.json"
SUPPORT_T = 2.0


def align(daily: dict[str, list[dict]], cutoff: str) -> tuple[list[str], dict[str, list[dict]]]:
    """Days before `cutoff` that every symbol has, and each symbol's rows for those days."""
    shared = None
    for rows in daily.values():
        days = {r["day"] for r in rows if r["day"] < cutoff}
        shared = days if shared is None else shared & days
    days = sorted(shared or ())
    keep = set(days)
    return days, {s: [r for r in rows if r["day"] in keep] for s, rows in daily.items()}


def _night(rows: list[dict], j: int) -> float:
    """Close-to-open return into day j, in percent, with that day's dividend added back."""
    return ((rows[j]["open"] + rows[j]["dividend"]) / rows[j - 1]["close"] - 1.0) * 100.0


def overnight_tug_picks(table: dict[str, list[dict]], i: int, p: dict) -> dict[str, str]:
    """The names `overnight_tug` would trade on day i: short the top n by average
    overnight return over the prior sessions, buy the bottom n."""
    if i < p["lookback_days"] + 1:
        return {}
    means = {s: fmean(_night(rows, j) for j in range(i - p["lookback_days"], i)) for s, rows in table.items()}
    if len(means) < 2 * p["n"]:
        return {}
    centre = fmean(means.values())
    excess = {s: m - centre for s, m in means.items()}
    ranked = sorted(excess, key=lambda s: (excess[s], s))
    picks = {s: "short" for s in ranked[::-1][: p["n"]] if excess[s] >= p["min_excess_pct"]}
    picks.update({s: "long" for s in ranked[: p["n"]] if excess[s] <= -p["min_excess_pct"]})
    return picks


def daily_reversal_picks(table: dict[str, list[dict]], i: int, p: dict) -> dict[str, str]:
    """The names `daily_reversal` would trade on day i: fade a wide move against the benchmark."""
    back = p["lookback_days"] + 1
    bench = p["benchmark"]
    if i < back or bench not in table:
        return {}

    def move(rows: list[dict]) -> float:
        base = rows[i - back]["close"]
        if p["include_gap"]:
            paid = sum(rows[j]["dividend"] for j in range(i - back + 1, i + 1))
            return ((rows[i]["open"] + paid) / base - 1.0) * 100.0
        paid = sum(rows[j]["dividend"] for j in range(i - back + 1, i))
        return ((rows[i - 1]["close"] + paid) / base - 1.0) * 100.0

    market = move(table[bench])
    picks = {}
    for s, rows in table.items():
        excess = move(rows) - market
        if s != bench and abs(excess) >= p["min_move_pct"]:
            picks[s] = "short" if excess > 0 else "long"
    return picks


PICKERS = {"overnight_tug": overnight_tug_picks, "daily_reversal": daily_reversal_picks}


def check_signal(strategy: str, params: dict, daily: dict[str, list[dict]], *, cutoff: str,
                 slippage_bps: float = 2.0) -> dict:
    """Trade the signal open to close on every shared day before `cutoff` and summarise it."""
    p = {**REGISTRY[strategy].DEFAULTS, **params}
    days, table = align(daily, cutoff)
    cost = 2.0 * slippage_bps / 100.0  # percent, both ends
    trades = []  # (day, side, net return in percent)
    for i, day in enumerate(days):
        for symbol, side in PICKERS[strategy](table, i, p).items():
            row = table[symbol][i]
            gross = (row["close"] / row["open"] - 1.0) * 100.0 * (1 if side == "long" else -1)
            trades.append((day, side, gross - cost))

    def summary(rows: list[tuple]) -> dict:
        by_day: dict[str, list[float]] = {}
        for day, _side, net in rows:
            by_day.setdefault(day, []).append(net)
        baskets = [fmean(v) for v in by_day.values()]
        return {"days": len(baskets), "trades": len(rows),
                "avg_pct": round(fmean(r[2] for r in rows), 4) if rows else 0.0,
                "day_avg_pct": round(fmean(baskets), 4) if baskets else 0.0,  # each day's trades averaged first
                "t": round(t_stat(baskets), 2)}

    total = summary(trades)
    years = {y: summary([r for r in trades if r[0][:4] == y]) for y in sorted({r[0][:4] for r in trades})}
    positive_years = sum(1 for v in years.values() if v["avg_pct"] > 0)
    return {
        "strategy": strategy, "params": params,
        "first_day": days[0] if days else None, "last_day": days[-1] if days else None, "sessions": len(days),
        **total,
        "gross_avg_pct": round(total["avg_pct"] + cost, 4) if trades else 0.0,
        "cost_pct": cost,
        "win_rate": round(sum(1 for r in trades if r[2] > 0) / len(trades), 3) if trades else 0.0,
        "long": summary([r for r in trades if r[1] == "long"]),
        "short": summary([r for r in trades if r[1] == "short"]),
        "years": years,
        "positive_years": positive_years,
        "supported": bool(trades) and total["avg_pct"] > 0 and total["t"] >= SUPPORT_T
        and positive_years > len(years) / 2,
    }


def run_history(daily: dict[str, list[dict]], lab_dir: Path, *, cutoff: str, now: datetime,
                base: Config | None = None) -> dict:
    """Check every active track whose signal is set at the open from daily data; write lab/history.json."""
    from .experiments import read_tracks

    base = base or Config()
    checks = {}
    for track in read_tracks(lab_dir):
        if track.get("status") == "active" and track["strategy"] in PICKERS:
            checks[track["id"]] = check_signal(track["strategy"], track["params"], daily, cutoff=cutoff,
                                               slippage_bps=base.broker.slippage_bps)
    out = {"at": now.isoformat(timespec="seconds"), "cutoff": cutoff, "symbols": sorted(daily), "checks": checks}
    lab_dir.mkdir(parents=True, exist_ok=True)
    (lab_dir / HISTORY).write_text(json.dumps(out, indent=2) + "\n")
    return out


def read_history(lab_dir: Path) -> dict | None:
    path = lab_dir / HISTORY
    return json.loads(path.read_text()) if path.exists() else None


def render_history(h: dict) -> list[str]:
    if not h or not h.get("checks"):
        return []
    lines = [
        "### Long-history check of the tracked signals",
        "",
        "Tracks that choose their trades at the open from daily information can have that choice replayed on years of daily "
        f"bars: the same rule and parameters, in at the open and out at the close, slippage taken off both ends. Every session "
        f"from {h['cutoff']} onwards (the 5-minute data) is left out, so this shares nothing with the design window, the "
        "holdout or the forward test. It checks the direction of the signal, not the strategy: there is no stop or target. "
        f"A signal is called supported only with a positive net average, a day-level t of {SUPPORT_T:g} or more, and a "
        "positive average in most calendar years. Nothing is promoted or retired on this check.",
        "",
        "| Track | Period | Days traded | Trades | Avg per trade, net | Before costs | Avg per day, net | t | Long leg | Short leg | Positive years | Supported |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for track, c in h["checks"].items():
        leg = lambda x: f"{x['avg_pct']:+.3f}% (t {x['t']:+.2f})" if x["trades"] else "n/a"  # noqa: E731
        lines.append(
            f"| `{track}` | {c['first_day']} to {c['last_day']} | {c['days']} | {c['trades']} | {c['avg_pct']:+.3f}% | "
            f"{c['gross_avg_pct']:+.3f}% | {c['day_avg_pct']:+.3f}% | {c['t']:+.2f} | {leg(c['long'])} | {leg(c['short'])} | "
            f"{c['positive_years']} of {len(c['years'])} | {'yes' if c['supported'] else 'no'} |"
        )
    lines += [
        "",
        "The per-day average takes each day's trades together first, and t is measured on those daily figures; the two averages "
        "differ when the days with many trades behave differently from the days with few. The legs show the per-trade average.",
        "",
    ]
    return lines
