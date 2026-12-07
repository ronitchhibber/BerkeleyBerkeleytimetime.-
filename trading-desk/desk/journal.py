"""Trade journal, decision log and performance statistics."""

from __future__ import annotations

import json
from math import sqrt
from pathlib import Path
from statistics import fmean, pstdev

from .models import Trade


def _group_stats(trades: list[Trade]) -> dict:
    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl < 0]
    gross_win = sum(t.pnl for t in wins)
    gross_loss = -sum(t.pnl for t in losses)
    return {
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(trades), 4) if trades else 0.0,
        "net_pnl": round(sum(t.pnl for t in trades), 2),
        "avg_win": round(gross_win / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gross_loss / len(losses), 2) if losses else 0.0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        "expectancy_r": round(fmean(t.r_multiple for t in trades), 3) if trades else 0.0,
    }


def compute_stats(trades: list[Trade], daily_equity: list[tuple[str, float]], starting_equity: float) -> dict:
    """Summary statistics. `daily_equity` is [(day, end-of-day equity), ...]."""
    stats = _group_stats(trades)
    stats["by_setup"] = {
        setup: _group_stats([t for t in trades if t.setup == setup]) for setup in sorted({t.setup for t in trades})
    }
    stats["by_side"] = {
        side: _group_stats([t for t in trades if t.side == side]) for side in sorted({t.side for t in trades})
    }
    stats["by_exit"] = {}
    for t in trades:
        stats["by_exit"][t.exit_reason] = stats["by_exit"].get(t.exit_reason, 0) + 1
    stats["starting_equity"] = round(starting_equity, 2)
    end_equity = daily_equity[-1][1] if daily_equity else starting_equity
    stats["ending_equity"] = round(end_equity, 2)
    stats["return_pct"] = round((end_equity / starting_equity - 1.0) * 100.0, 3) if starting_equity else 0.0
    peak, max_dd = starting_equity, 0.0
    returns, prev = [], starting_equity
    for _, eq in daily_equity:
        peak = max(peak, eq)
        max_dd = max(max_dd, (peak - eq) / peak if peak > 0 else 0.0)
        returns.append(eq / prev - 1.0 if prev > 0 else 0.0)
        prev = eq
    stats["max_drawdown_pct"] = round(max_dd * 100.0, 3)
    stats["days"] = len(daily_equity)
    stats["worst_day_pct"] = round(min(returns) * 100.0, 3) if returns else 0.0
    stats["best_day_pct"] = round(max(returns) * 100.0, 3) if returns else 0.0
    sd = pstdev(returns) if len(returns) > 1 else 0.0
    stats["sharpe_daily_annualized"] = round(fmean(returns) / sd * sqrt(252), 2) if sd > 0 else None
    return stats


def render_report(stats: dict, *, title: str, notes: list[str] | None = None, rejections: dict | None = None) -> str:
    def money(x):
        return f"{x:,.2f}"

    pf = stats.get("profit_factor")
    sharpe = stats.get("sharpe_daily_annualized")
    lines = [f"# {title}", ""]
    for note in notes or []:
        lines.append(f"> {note}")
    if notes:
        lines.append("")
    lines += [
        "| Metric | Value |",
        "|---|---|",
        f"| Sessions | {stats['days']} |",
        f"| Trades | {stats['trades']} ({stats['wins']} wins / {stats['losses']} losses) |",
        f"| Win rate | {stats['win_rate'] * 100:.1f}% |",
        f"| Net P&L | {money(stats['net_pnl'])} |",
        f"| Return | {stats['return_pct']:+.2f}% |",
        f"| Expectancy | {stats['expectancy_r']:+.3f} R per trade |",
        f"| Profit factor | {pf if pf is not None else 'n/a'} |",
        f"| Avg win / avg loss | {money(stats['avg_win'])} / {money(stats['avg_loss'])} |",
        f"| Max drawdown (daily closes) | {stats['max_drawdown_pct']:.2f}% |",
        f"| Best / worst day | {stats['best_day_pct']:+.2f}% / {stats['worst_day_pct']:+.2f}% |",
        f"| Sharpe (daily, annualized) | {sharpe if sharpe is not None else 'n/a'} |",
        f"| Equity | {money(stats['starting_equity'])} -> {money(stats['ending_equity'])} |",
        "",
    ]
    for label, key in (("By setup", "by_setup"), ("By side", "by_side")):
        if stats.get(key):
            lines += [f"## {label}", "", "| Group | Trades | Win rate | Net P&L | Expectancy (R) |", "|---|---|---|---|---|"]
            for name, s in stats[key].items():
                lines.append(
                    f"| {name} | {s['trades']} | {s['win_rate'] * 100:.1f}% | {money(s['net_pnl'])} | {s['expectancy_r']:+.3f} |"
                )
            lines.append("")
    if stats.get("by_exit"):
        lines += ["## Exits", ""] + [f"- {k}: {v}" for k, v in sorted(stats["by_exit"].items())] + [""]
    if rejections:
        lines += ["## Signals turned down", ""] + [f"- {k}: {v}" for k, v in rejections.items()] + [""]
    return "\n".join(lines)


class Journal:
    """Append-only JSONL logs of trades and decisions, plus in-memory copies."""

    def __init__(self, directory: Path | None = None):
        self.directory = directory
        self.trades: list[Trade] = []
        self.decisions: list[dict] = []
        self.daily_equity: list[tuple[str, float]] = []
        if directory is not None:
            directory.mkdir(parents=True, exist_ok=True)

    def _append(self, name: str, row: dict) -> None:
        if self.directory is None:
            return
        with (self.directory / name).open("a") as fh:
            fh.write(json.dumps(row, default=str) + "\n")

    def trade(self, trade: Trade) -> None:
        self.trades.append(trade)
        self._append("trades.jsonl", trade.to_dict())

    def decision(self, row: dict) -> None:
        self.decisions.append(row)
        self._append("decisions.jsonl", row)

    def end_of_day(self, day: str, equity: float) -> None:
        self.daily_equity.append((day, equity))
        self._append("equity.jsonl", {"day": day, "equity": round(equity, 2)})

    def rejections(self) -> dict:
        counts: dict[str, int] = {}
        for d in self.decisions:
            if not d.get("approved"):
                key = f"{d.get('stage', '?')}: {d.get('reason', '')}"
                counts[key] = counts.get(key, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: -kv[1]))

    def day_slice(self, day: str) -> tuple[list[Trade], list[dict]]:
        trades = [t for t in self.trades if t.exit_ts.date().isoformat() == day]
        decisions = [d for d in self.decisions if str(d.get("ts", "")).startswith(day)]
        return trades, decisions
