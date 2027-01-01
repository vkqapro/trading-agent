"""Offline comparisons only. Nothing here can select a strategy for the IBKR worker."""

from datetime import date, datetime

from .engine import CAPITAL, ET, STEP, budget, closing, contiguous, entry_window, scan, size
from .market import STATE, publish, read_days, universe
from .replay import replay_day, summary

MIN_BASKET = 8
TRAIN = 40
TEST = 20


def strength(series, at, closed, used):
    """Allow breakouts only in the strongest quarter of a broadly rising local basket."""
    picks = scan(series, at, closed, used)
    if not picks:
        return []
    moves = {
        symbol: rows[-1].close / rows[0].open - 1
        for symbol, rows in series.items()
        if contiguous(rows, at)
    }
    n = len(moves)
    if n < MIN_BASKET or 5 * sum(move > 0 for move in moves.values()) < 3 * n:
        return []
    leaders = sorted(moves, key=lambda s: (-moves[s], s))[: (n + 3) // 4]
    return [p for p in picks if p.symbol in leaders]


def retest(series, at, closed, used):
    """Require a one-bar retest and recovery of the range high, then size a new bracket."""
    if not entry_window(at):
        return []
    current = {s: bars for s, bars in series.items() if contiguous(bars, at)}
    previous = {s: bars[:-1] for s, bars in current.items()}
    picks = []
    for original in scan(previous, at - STEP, closed, used):
        rows = current[original.symbol]
        ceiling = max(b.high for b in rows[:6])
        last = rows[-1]
        if not (original.stop < last.low <= ceiling < last.close and last.close > last.open):
            continue
        entry, stop = last.close + 1, min(b.low for b in rows[-3:]) - 1
        if 0.002 <= (entry - stop) / entry <= 0.012 and last.close * last.volume >= 100_000_000:
            plan = size(original.symbol, entry, stop, budget(closed), CAPITAL + min(0, sum(closed)))
            if plan:
                picks.append(plan)
    return picks


def cohort(data, through, now):
    """Freeze today's eligible basket at 10:05, without testing whether exits are available."""
    selected, excluded = {}, {}
    for day in sorted(data):
        end = closing(day)
        if day > through or not end or end > now:
            continue
        at = end.replace(hour=10, minute=5)
        names = {s: rows for s, rows in data[day].items() if contiguous(rows[:7], at)}
        if len(names) >= MIN_BASKET:
            selected[day] = names
        else:
            excluded[str(day)] = len(names)
    return selected, excluded


def qualifies(stats):
    """Research eligibility, never an arming decision. Require both goals each traded day."""
    return (
        stats["count"] >= 20
        and stats["traded"] >= 10
        and stats["success"] == stats["traded"]
        and stats["incomplete"] == 0
        and stats["net"] > 0
    )


def evaluate(results):
    dates = [day["date"] for day in next(iter(results.values()))]
    if dates != sorted(set(dates)) or any(
        [d["date"] for d in rows] != dates for rows in results.values()
    ):
        raise ValueError("Strategies require identical ordered dates")
    if len(dates) <= TRAIN:
        raise ValueError("Need more than 40 eligible sessions for walk-forward scoring")
    folds, policy = [], []
    for i in range(TRAIN, len(dates), TEST):
        training = {name: summary(days[i - TRAIN : i]) for name, days in results.items()}
        eligible = [name for name, stats in training.items() if qualifies(stats)]
        choice = min(eligible, key=lambda name: (-training[name]["net"], name), default=None)
        block = {name: days[i : i + TEST] for name, days in results.items()}
        if choice is not None:
            policy.extend(block[choice])
        folds.append(
            dict(
                train_start=dates[i - TRAIN],
                train_end=dates[i - 1],
                training=training,
                choice=choice,
                test_start=dates[i],
                test_end=dates[min(i + TEST, len(dates)) - 1],
                test={name: summary(days) for name, days in block.items()},
            )
        )
    # For the paired comparison only, drop the same date from every model if any exit is unknown.
    # Never let this retrospective exclusion hide a failed training day or affect the policy.
    missing = {d["date"] for days in results.values() for d in days[TRAIN:] if d["net"] is None}
    paired = {
        name: summary([d for d in days[TRAIN:] if d["date"] not in missing])
        for name, days in results.items()
    }
    return dict(
        folds=folds,
        policy=summary(policy),
        cash_sessions=len(dates) - TRAIN - len(policy),
        comparison=paired,
        excluded_incomplete=sorted(missing),
    )


def sensitivity(days):
    """Ex post costs only; keep the baseline positions and fills fixed."""
    trades = [t for d in days if d["net"] is not None for t in d["trades"]]
    stressed = [t["pnl"] - 200 - 2 * t["qty"] for t in trades]
    ranked = sorted(t["pnl"] for t in trades)
    return dict(
        stressed_net=sum(stressed),
        stressed_wins=sum(x > 0 for x in stressed),
        without_two_best=sum(ranked[:-2]) if len(ranked) > 2 else None,
    )


def experiment(through: date):
    now = datetime.now(ET)
    names = universe()
    data, errors = read_days(names)
    if errors:
        raise ValueError("Unreadable five-minute history: " + ", ".join(errors))
    days, thin = cohort(data, through, now)
    rules = {"baseline": scan, "strength": strength, "retest": retest}
    results = {
        name: [replay_day(series, day, scanner=fn) for day, series in days.items()]
        for name, fn in rules.items()
    }
    report = evaluate(results)
    unmatched = set(report["excluded_incomplete"])
    for key, rows in results.items():
        matched = [d for d in rows[TRAIN:] if d["date"] not in unmatched]
        stats = report["comparison"][key]
        stats.update(sensitivity(matched))
        stats["full_basket"] = summary([d for d in matched if d["symbols"] == len(names)])
    report.update(
        generated=now.isoformat(),
        through=str(through),
        universe=names,
        training_size=TRAIN,
        test_size=TEST,
        min_basket=MIN_BASKET,
        excluded_thin=thin,
        eligible=len(days),
        first=str(min(days)),
        last=str(max(days)),
        baskets={str(d): sorted(rows) for d, rows in days.items()},
        results=results,
        units="USD cents",
        mode="offline historical simulation",
    )
    publish(STATE / f"walk-forward-{through}.json", report)
    return report


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", required=True, type=date.fromisoformat)
    try:
        report = experiment(parser.parse_args().through)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps({k: report[k] for k in ("eligible", "cash_sessions", "comparison")}, indent=2))
