"""Offline study: reclaim after an overnight gap down, with 2.5R room before yesterday's close."""
import argparse
from datetime import date, datetime, timedelta
from itertools import product
from pathlib import Path

from .engine import CAPITAL, ET, MAX_ATTEMPTS, STEP, budget, closing, contiguous, entry_window, scan, size
from .market import publish, read_days, universe
from .monthly import monthly
from .replay import replay_day, summary
from .session_evidence import MIN_NET, STRETCH_NET


def previous_session(day):
    prior = day - timedelta(days=1)
    for _ in range(10):
        if closing(prior):
            return prior
        prior -= timedelta(days=1)
    return None


def prior_closes(series, day):
    end = closing(day) if day else None
    if not end:
        return {}
    result = {}
    for symbol, bars in series.items():
        matches = [b for b in bars if b.at == end - STEP]
        if len(matches) == 1:
            b = matches[0]
            if b.volume > 0 and 0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high:
                result[symbol] = b.close
    return result


def gap_scan(prior, history, at, closed, used, *, delay=0, ranking="turnover"):
    signal_at = at - delay * STEP
    if (not entry_window(at) or not entry_window(signal_at)
            or at >= at.replace(hour=11, minute=30) or len(used) >= MAX_ATTEMPTS):
        return []
    picks = []
    for symbol, rows in history.items():
        yesterday = prior.get(symbol, 0)
        if not yesterday or symbol in used or not contiguous(rows, at):
            continue
        before = rows[:-delay] if delay else rows
        opening = before[0].open
        # Require a 1%–5% down gap and valid volume before finding a reclaim.
        if not yesterday * 95 <= opening * 100 <= yesterday * 99:
            continue
        ceiling = max(b.high for b in before[:3])
        bar = before[-1]
        turnover = bar.close * bar.volume
        if not (before[-2].close <= ceiling < bar.close and bar.close > bar.open and turnover >= 100_000_000):
            continue
        entry = bar.close + 1
        stop = min(b.low for b in before[-3:]) - 1
        if not entry * 2 <= (entry - stop) * 1000 <= entry * 12:
            continue
        # Do not enter a stale setup if the intervening tape already breached the stop or reached the target.
        plan = size(symbol, entry, stop, budget(closed), CAPITAL + min(0, sum(closed)))
        if (not plan or plan.target > yesterday or any(
                b.low <= stop or b.high >= plan.target for b in rows[len(before):])):
            continue
        priority = -turnover if ranking == "turnover" else -(yesterday - opening) / yesterday
        picks.append((priority, symbol, plan))
    return [plan for _, _, plan in sorted(picks)]


def study(data, start, end):
    rows = {"baseline": []}
    arms = tuple(product((0, 1), ("turnover", "gap")))
    rows.update({f"gap_{ranking}_delay{delay}": [] for delay, ranking in arms})
    for day in sorted(d for d in data if start <= d <= end and closing(d)):
        prior_day = previous_session(day)
        prior = prior_closes(data.get(prior_day, {}), prior_day)
        at = closing(day).replace(hour=10, minute=5)
        available = {s: bars for s, bars in data[day].items() if s in prior and contiguous(bars[:7], at)}
        if len(available) < 8:
            continue
        rows["baseline"].append(replay_day(available, day, scanner=scan))
        for delay, ranking in arms:
            def candidate(history, at, closed, used):
                return gap_scan(prior, history, at, closed, used, delay=delay, ranking=ranking)
            rows[f"gap_{ranking}_delay{delay}"].append(replay_day(available, day, scanner=candidate))
    if not rows["baseline"]:
        raise ValueError("No sessions with sufficient matched opening and previous-close data")
    excluded = sorted({row["date"] for arm in rows.values() for row in arm if row["net"] is None})
    excluded_set = set(excluded)
    results = {name: [row for row in arm if row["date"] not in excluded_set] for name, arm in rows.items()}
    return dict(start=start.isoformat(), end=end.isoformat(), mode="Retrospective simulation, not holdout or broker evidence",
                data_qualified=len(rows["baseline"]), excluded_incomplete=excluded,
                summary={name: summary(arm) for name, arm in results.items()}, results=results,
                months={name: monthly(arm, target=MIN_NET, stretch=STRETCH_NET) for name, arm in results.items()})


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    cli.add_argument("--through", type=date.fromisoformat, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    if args.start > args.through or args.through >= datetime.now(ET).date():
        cli.error("Use an ordered range of completed dates")
    symbols = universe()
    data, errors = read_days(symbols)
    report = study(data, args.start, args.through)
    report.update(symbols=symbols, file_errors=errors)
    publish(args.out, report)
    for arm, row in report["summary"].items():
        print(arm, row, {m: x["net"] for m, x in report["months"][arm].items()})


if __name__ == "__main__":
    main()
