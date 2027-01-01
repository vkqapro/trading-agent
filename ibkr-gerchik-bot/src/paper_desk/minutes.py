"""Offline sensitivity: five-minute decisions, minute-by-minute limit and exit simulation."""

import argparse
import csv
from datetime import date, datetime, timedelta
import json

from .engine import Bar, ET, STEP, FLATTEN, closing, entry_window
from .market import BARS, STATE, cents, publish, read_days, universe
from .replay import replay_day, score, settle, summary
from .walk_forward import strength, sensitivity

MINUTE = timedelta(minutes=1)
DELAYS = (0, 1, 2, 5)


def minutes(symbol, dates):
    result = {}
    with (BARS / f"{symbol}__intraday_1m.csv").open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            stamp = datetime.fromisoformat(row["date"])
            if stamp.utcoffset() is None:
                raise ValueError(f"Naive timestamp: {symbol}")
            t = stamp.astimezone(ET)
            if t.date() not in dates:
                continue
            if t in result or t.second or t.microsecond:
                raise ValueError(f"Ambiguous minute: {symbol} {t}")
            result[t] = Bar(
                t, *(cents(row[k]) for k in ("open", "high", "low", "close")), int(float(row["volume"]))
            )
    return result


def simulate(series, tape, day, delay, scanner=strength):
    if delay not in DELAYS:
        raise ValueError("Unknown delay")
    end = closing(day)
    at = end.replace(hour=10, minute=5)
    used, trades, signals = set(), [], []
    plan = entered = missing = None
    while at <= end - FLATTEN:
        if plan is None and not at.minute % 5 and entry_window(at) and entry_window(at + delay * MINUTE):
            history = {s: [b for b in rows if b.at + STEP <= at] for s, rows in series.items()}
            picks = scanner(history, at, [t["pnl"] for t in trades], used)
            if picks:
                plan = picks[0]
                used.add(plan.symbol)
                start = at + delay * MINUTE
                signals.append(
                    dict(
                        symbol=plan.symbol, signal=at.strftime("%H:%M"), eligible=start.strftime("%H:%M")
                    )
                )
        if plan is not None and at >= start:
            b = tape.get(plan.symbol, {}).get(at)
            if (
                not b
                or b.at != at
                or b.volume <= 0
                or not 0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
            ):
                missing = f"{plan.symbol} {at:%H:%M}"
                break
            if entered is None:
                if b.open <= plan.stop and at == start:
                    signals[-1]["result"] = "Opening gap"
                    plan = None
                elif b.low < plan.entry:
                    entered = at
                elif at + MINUTE >= start + STEP:
                    signals[-1]["result"] = "Expired"
                    plan = None
            if plan is not None and entered is not None:
                # A resting limit gapped through the stop after activation is already exposed.
                if at == entered and at > start and b.open <= plan.stop:
                    action, trade = settle(plan, entered - MINUTE, b, end)
                    trade["start"] = entered.strftime("%H:%M")
                else:
                    action, trade = settle(plan, entered, b, end)
                if trade:
                    trades.append(trade)
                    signals[-1]["result"] = action
                    plan = entered = None
        at += MINUTE
    return dict(
        date=str(day),
        attempts=len(signals),
        signals=signals,
        trades=trades,
        missing=missing,
        **score(trades, complete=missing is None and plan is None),
    )


def paired(results):
    dates = [d["date"] for d in next(iter(results.values()))]
    if dates != sorted(set(dates)) or any(
        [d["date"] for d in rows] != dates for rows in results.values()
    ):
        raise ValueError("Mismatched dates")
    excluded = {}
    for key, rows in results.items():
        for row in rows:
            if row["net"] is None:
                excluded.setdefault(row["date"], {})[key] = row["missing"]
    totals = {}
    for key, rows in results.items():
        matched = [d for d in rows if d["date"] not in excluded]
        totals[key] = summary(matched) | sensitivity(matched)
    return totals, excluded


def study(through):
    ref = json.loads((STATE / f"walk-forward-{through}.json").read_text(encoding="utf-8"))
    names = ref["universe"]
    if names != universe() or ref["through"] != str(through):
        raise ValueError("Reference universe or cutoff changed")
    data, errors = read_days(names)
    if errors:
        raise ValueError(f"Invalid five-minute cache: {errors}")
    dates = {
        date.fromisoformat(d["date"]): d
        for d in ref["results"]["strength"][ref["training_size"] :]
        if d["date"] not in ref["excluded_incomplete"]
    }
    tape = {s: minutes(s, dates) for s in names}
    results = {str(lag): [] for lag in DELAYS}
    for day, original in dates.items():
        series = {s: data[day][s] for s in ref["baskets"][str(day)]}
        if replay_day(series, day, scanner=strength) != original:
            raise ValueError(f"Five-minute baseline changed on {day}")
        for lag in DELAYS:
            results[str(lag)].append(simulate(series, tape, day, lag))
    totals, excluded = paired(results)
    if not totals["0"]["sessions"]:
        raise ValueError("No complete paired dates")
    controls = {
        name: summary([d for day, d in dates.items() if (str(day) in excluded) == omitted])
        for name, omitted in [("matched", False), ("omitted", True)]
    }
    report = dict(
        mode="Historical simulation only; not broker or shadow fills",
        through=str(through),
        original_five_minute=controls,
        units="USD cents",
        eligible=len(dates),
        excluded_before=ref["excluded_incomplete"],
        missing_minutes=excluded,
        delays_minutes=DELAYS,
        lifetime_minutes=5,
        totals=totals,
        results=results,
    )
    publish(STATE / f"minutes-{through}.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", required=True, type=date.fromisoformat)
    report = study(parser.parse_args().through)
    print(json.dumps({k: report[k] for k in ("eligible", "missing_minutes", "totals")}, indent=2))
