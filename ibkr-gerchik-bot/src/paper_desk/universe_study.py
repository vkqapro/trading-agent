"""Fixed Q4 2026 universe comparison. Offline only, no worker configuration changes."""

from datetime import date, datetime
from collections import defaultdict
from statistics import median

from src.symbol_universe import load_stock_symbols
from .engine import ET, closing, contiguous, scan
from .holdout import sessions
from .market import STATE, WATCH, publish, read_days
from .monthly import monthly, TARGET, STRETCH
from .replay import replay_day, summary, score
from .walk_forward import strength, MIN_BASKET, sensitivity


def compare():
    names = sorted(set(load_stock_symbols()))
    dates = sessions(date(2026, 10, 1), date(2027, 1, 1))
    if closing(dates[-1]) > datetime.now(ET) or not set(WATCH) <= set(names):
        raise ValueError("Quarter not closed or pilot unavailable")
    data = {d: {} for d in dates}
    for i in range(0, len(names), 20):
        batch, errors = read_days(names[i : i + 20])
        if errors:
            raise ValueError(f"Bad inputs: {errors}")
        for d in dates:
            data[d].update(batch.get(d, {}))
    results = defaultdict(list)
    coverage = {}
    for d, series in data.items():
        at = closing(d).replace(hour=10, minute=5)
        basket = {s: r for s, r in series.items() if contiguous(r[:7], at)}
        pilot = {s: r for s, r in basket.items() if s in WATCH}
        coverage[str(d)] = sorted(basket)
        for group, stocks in [("pilot", pilot), ("all", basket)]:
            for label, rule in [("breakout", scan), ("strength", strength)]:
                if len(stocks) < MIN_BASKET:
                    row = dict(
                        date=str(d), symbols=len(stocks), attempts=0, trades=[], **score([], False)
                    )
                else:
                    row = replay_day(stocks, d, scanner=rule)
                results[f"{group}_{label}"].append(row)
    excluded = sorted({r["date"] for rows in results.values() for r in rows if r["net"] is None})
    sizes = list(map(len, coverage.values()))
    totals = {}
    for k, rows in results.items():
        matched = [r for r in rows if r["date"] not in excluded]
        totals[k] = summary(matched) | sensitivity(matched)
    report = dict(
        mode="Offline 5m next bar; USD cents. Current membership, not point in time.",
        target=TARGET,
        stretch=STRETCH,
        configured=names,
        pilot=WATCH,
        scheduled=len(dates),
        opening_counts=[min(sizes), median(sizes), max(sizes)],
        opening_symbols=coverage,
        eligible_unique=len(set().union(*coverage.values())),
        excluded_from_paired=excluded,
        paired=totals,
        monthly={k: monthly(rows) for k, rows in results.items()},
        results=results,
    )
    publish(STATE / "universe-q4-2026.json", report)
    return report


if __name__ == "__main__":
    r = compare()
    print(
        {
            k: r[k]
            for k in (
                "scheduled",
                "opening_counts",
                "eligible_unique",
                "excluded_from_paired",
                "paired",
                "monthly",
            )
        }
    )
