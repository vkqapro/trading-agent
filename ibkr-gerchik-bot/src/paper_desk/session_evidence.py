"""Close evidence and scorecards. No broker, strategy, or config imports."""
from datetime import date, datetime, timedelta
import json

from .engine import ET, closing
from .market import publish
from .monthly import monthly

MIN_NET = 100_000
STRETCH_NET = 500_000
SOURCE = "ibkr-paper-close-v2"
CLOSE_WINDOW = timedelta(minutes=5)


def close_window(end, at):
    return at.utcoffset() is not None and end <= at < end + CLOSE_WINDOW


def validate(row):
    if not isinstance(row, dict) or row.get("source") != SOURCE:
        raise ValueError("Unknown close evidence")
    day = date.fromisoformat(row["date"])
    at = datetime.fromisoformat(row["verified_at"])
    end = closing(day)
    net, trades = row["net"], row["trades"]
    if (row["date"] != day.isoformat() or not end or not close_window(end, at) or row.get("flat") is not True
            or row.get("execution_scope") != "worker-client"
            or type(row.get("coverage_complete")) is not bool
            or type(net) is not int or type(trades) is not int or trades < 0
            or (not trades and net != 0)):
        raise ValueError("Invalid close evidence")
    return row


def record_close(directory, end, clock, reconcile, *, coverage_complete=False):
    """One session; never turn a broker error, early halt or local zero into a flat close."""
    if not close_window(end, clock()):
        raise ValueError("Outside close verification window")
    net, trades = reconcile()
    at = clock()
    row = validate(dict(source=SOURCE, date=end.date().isoformat(), verified_at=at.isoformat(),
                        net=net, trades=trades, flat=True, execution_scope="worker-client",
                        coverage_complete=coverage_complete))
    publish(directory / "close-evidence" / f"{row['date']}.json", row)
    return row


def scorecard(directory, now):
    today = now.astimezone(ET).date()
    sessions, errors = [], []
    for path in sorted((directory / "close-evidence").glob("*.json")):
        try:
            row = validate(json.loads(path.read_text(encoding="utf-8")))
            if row["date"] != path.stem or datetime.fromisoformat(row["verified_at"]) > now:
                raise ValueError("Invalid evidence date")
            sessions.append({key: row[key] for key in
                             ("date", "verified_at", "net", "trades", "flat", "coverage_complete", "execution_scope")})
        except (OSError, ValueError, TypeError, KeyError):
            errors.append(path.name)
    # A month's P&L includes every market session; absent sessions are never assumed to be no-trade days.
    # Client-scoped fills are useful diagnostics, not proof of a complete dedicated-account month.
    # Only an independently verified account-wide statement could support scoring; none is ingested here.
    marks = [dict(date=row["date"], net=None) for row in sessions]
    if sessions:
        day = today
        while day.month == today.month and not closing(day):
            day -= timedelta(days=1)
        if day.month == today.month and day.isoformat() > marks[-1]["date"]:
            marks.append(dict(date=day.isoformat(), net=None))
    months = monthly(marks, target=MIN_NET, stretch=STRETCH_NET)
    for month in months.values():
        month["observed_sessions"] = 0
    for row in sessions:
        month = months[row["date"][:7]]
        month["observed"] += row["net"]
        month["observed_sessions"] += 1
    return dict(source=SOURCE, as_of=today.isoformat(), target=MIN_NET, stretch=STRETCH_NET,
                latest=sessions[-1] if sessions else None,
                current=next((row for row in reversed(sessions) if row["date"] == today.isoformat()), None),
                verified_sessions=len(sessions), covered_sessions=sum(row["coverage_complete"] for row in sessions),
                traded_sessions=sum(row["trades"] > 0 for row in sessions),
                positive_sessions=sum(row["trades"] > 0 and row["net"] > 0 for row in sessions),
                months=months, errors=errors)
