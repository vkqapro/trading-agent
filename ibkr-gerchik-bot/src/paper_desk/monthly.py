"""Net USD cents by complete exchange month. No broker or execution dependencies."""

from calendar import monthrange
from datetime import date
import json

from .engine import closing
from .market import STATE, publish

TARGET = 20_000
STRETCH = 50_000


def monthly(days, *, target=TARGET, stretch=STRETCH):
    amounts = {}
    for row in days:
        day = date.fromisoformat(row["date"])
        if (
            day in amounts
            or not closing(day)
            or (row["net"] is not None and type(row["net"]) is not int)
        ):
            raise ValueError("Invalid session or P&L")
        amounts[day] = row["net"]
    if not amounts:
        return {}
    start = min(amounts).replace(day=1)
    result = {}
    while start <= max(amounts):
        dates = [start.replace(day=i) for i in range(1, monthrange(start.year, start.month)[1] + 1)]
        expected = [d for d in dates if closing(d)]
        missing = [str(d) for d in expected if amounts.get(d) is None]
        subtotal = sum(amounts.get(d) or 0 for d in expected)
        result[start.strftime("%Y-%m")] = dict(
            missing=missing,
            observed=subtotal,
            net=None if missing else subtotal,
            met=None if missing else subtotal >= target,
            stretch_met=None if missing else subtotal >= stretch,
        )
        start = date.fromordinal(dates[-1].toordinal() + 1)
    return result


if __name__ == "__main__":
    reports = {}
    for name in (
        "spring-2026",
        "spring-flexible-2026",
        "regimes-q1-2026",
        "replay",
        "universe-q4-2026",
        "selection-q4-2026",
        "levels-q4-2026",
        "compression-h2-2026",
        "backfill-q3-2026",
    ):
        path = STATE / f"{name}.json"
        if not path.exists():
            continue
        raw = json.loads(path.read_text(encoding="utf-8"))
        arms = {"baseline": raw["days"]} if name == "replay" else raw["results"]
        reports[name] = {key: monthly(rows) for key, rows in arms.items()}
    publish(
        STATE / "monthly.json",
        dict(mode="Simulation only, USD cents", target=TARGET, stretch=STRETCH, reports=reports),
    )
    for name, arms in reports.items():
        for key, months in arms.items():
            print(name, key, {m: r["net"] for m, r in months.items()})
