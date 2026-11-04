"""Completed-bar-only RTH time alignment for future multi-timeframe research."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pandas as pd


NEW_YORK = ZoneInfo("America/New_York")
RTH_OPEN = time(9, 30)
RTH_CLOSE = time(16, 0)


def rth_hour_bucket(timestamp: pd.Timestamp) -> tuple[pd.Timestamp, pd.Timestamp] | None:
    """Return exchange-local [start, end) bucket; final RTH segment is 30m.

    The input is converted to America/New_York before session logic so DST
    transitions do not change the 09:30â€“16:00 exchange session definition.
    """
    ts = pd.Timestamp(timestamp)
    if ts.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    local = ts.tz_convert(NEW_YORK)
    if local.weekday() >= 5 or not (RTH_OPEN <= local.time() < RTH_CLOSE):
        return None
    local_dt = local.to_pydatetime()
    open_at_dt = datetime.combine(local_dt.date(), RTH_OPEN, tzinfo=NEW_YORK)
    minutes = int((local_dt - open_at_dt).total_seconds() // 60)
    if minutes >= 360:
        return pd.Timestamp(datetime.combine(local_dt.date(), time(15, 30), tzinfo=NEW_YORK)), pd.Timestamp(datetime.combine(local_dt.date(), RTH_CLOSE, tzinfo=NEW_YORK))
    start = pd.Timestamp(open_at_dt + timedelta(minutes=60 * (minutes // 60)))
    return start, start + timedelta(minutes=60)


def resample_completed_rth_hourly(frame: pd.DataFrame, *, source_minutes: int = 5) -> pd.DataFrame:
    """Aggregate only complete RTH hourly segments from lower-resolution bars.

    No absent interval is forward-filled.  The 15:30â€“16:00 segment is emitted
    only when all expected source bars exist and is marked with `duration_minutes
    = 30`, preventing a fictitious 60-minute close.
    """
    required = {"date", "open", "high", "low", "close", "volume"}
    if not required.issubset(frame.columns):
        raise ValueError("OHLCV_SCHEMA_REQUIRED")
    if 60 % source_minutes:
        raise ValueError("source_minutes must divide 60")
    rows: dict[tuple[pd.Timestamp, pd.Timestamp], list[pd.Series]] = {}
    for _, row in frame.iterrows():
        stamp = pd.Timestamp(row["date"])
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize("UTC")
        bucket = rth_hour_bucket(stamp)
        if bucket is not None:
            rows.setdefault(bucket, []).append(row)
    out: list[dict[str, object]] = []
    for (start, end), source in sorted(rows.items(), key=lambda item: item[0][0]):
        duration = int((end - start).total_seconds() // 60)
        expected = duration // source_minutes
        # Require unique source timestamps as a basic no-duplicate completeness
        # gate.  Exact calendar/holiday handling belongs to the data provider.
        stamps = {pd.Timestamp(row["date"]).tz_convert("UTC") if pd.Timestamp(row["date"]).tzinfo else pd.Timestamp(row["date"]).tz_localize("UTC") for row in source}
        if len(stamps) != expected:
            continue
        ordered = sorted(source, key=lambda row: pd.Timestamp(row["date"]))
        out.append({"date": start.tz_convert("UTC"), "open": float(ordered[0]["open"]),
                    "high": max(float(row["high"]) for row in ordered), "low": min(float(row["low"]) for row in ordered),
                    "close": float(ordered[-1]["close"]), "volume": sum(float(row["volume"]) for row in ordered),
                    "duration_minutes": duration, "is_complete": True})
    return pd.DataFrame(out)
