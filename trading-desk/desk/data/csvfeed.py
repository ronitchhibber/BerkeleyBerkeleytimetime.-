"""CSV bar files: timestamp,symbol,open,high,low,close,volume (ISO-8601 timestamps)."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

from ..models import ET, SESSION_CLOSE, SESSION_OPEN, Bar

FIELDS = ["timestamp", "symbol", "open", "high", "low", "close", "volume"]


def read_csv(path: str | Path, *, regular_hours_only: bool = True) -> list[Bar]:
    """Load bars sorted by (timestamp, symbol). Naive timestamps are read as US/Eastern."""
    bars: list[Bar] = []
    with Path(path).open(newline="") as fh:
        reader = csv.DictReader(fh)
        missing = set(FIELDS) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path}: missing columns {sorted(missing)}")
        for row in reader:
            ts = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
            ts = ts.replace(tzinfo=ET) if ts.tzinfo is None else ts.astimezone(ET)
            if regular_hours_only and not (SESSION_OPEN <= ts.time() < SESSION_CLOSE):
                continue
            bars.append(
                Bar(
                    symbol=row["symbol"].upper(),
                    ts=ts,
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row["volume"]),
                )
            )
    bars.sort(key=lambda b: (b.ts, b.symbol))
    return bars


def write_csv(path: str | Path, bars: list[Bar]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(FIELDS)
        for b in bars:
            writer.writerow([b.ts.isoformat(), b.symbol, b.open, b.high, b.low, b.close, b.volume])
