"""Offline matched first-signal execution study. No broker imports or order routing."""

import argparse
from datetime import date, datetime
import json

from .engine import DAILY, ET, FLATTEN, SLIP, STEP, closing, entry_window, size
from .entries import LAGS, overlay, pullback, sweep
from .market import ROOT, STATE, publish, read_days, universe
from .minutes import MINUTE, minutes
from .replay import score, settle, summary
from .walk_forward import sensitivity, strength

METHODS = ("limit", "market", "confirm")


def trial(kind, plan, high, start, tape, end):
    if kind not in METHODS:
        raise ValueError("Unknown method")
    entered = None
    at = start
    while at <= end - FLATTEN:
        b = tape.get(at)
        if (
            not b
            or b.at != at
            or b.volume <= 0
            or not 0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
        ):
            raise ValueError(f"{plan.symbol} {at:%H:%M}")
        if entered is None:
            if b.open <= plan.stop and (at == start or kind == "confirm"):
                return None
            if kind == "limit":
                ready = b.low < plan.entry
            else:
                ready = kind == "market" or b.high > high
                if ready:
                    price = b.open if kind == "market" else max(high + 1, b.open)
                    plan = size(plan.symbol, price + SLIP, plan.stop, DAILY)
                    if not plan:
                        return None
                elif b.low <= plan.stop:
                    return None
            if ready:
                entered = at
            elif at + MINUTE >= start + STEP:
                return None
        if entered is not None:
            # Only a resting limit uses the limit-specific first-bar guard. A gap
            # through a previously resting order is already exposed at the open.
            first_limit = kind == "limit" and b.open > plan.stop
            stamp = entered if first_limit else entered - MINUTE
            _, trade = settle(plan, stamp, b, end)
            if trade:
                return trade | {"start": entered.strftime("%H:%M")}
        at += MINUTE
    raise ValueError("Unresolved position")


def first(series, day, rule, lag):
    at = closing(day).replace(hour=10, minute=5)
    while entry_window(at + lag * MINUTE):
        history = {s: [b for b in rows if b.at + STEP <= at] for s, rows in series.items()}
        picks = rule(history, at, [], set())
        if picks:
            plan = picks[0]
            return at, plan, history[plan.symbol][-1].high
        at += STEP
    return None


def compare(through):
    def load(name):
        return json.loads((STATE / f"{name}-{through}.json").read_text(encoding="utf-8"))

    ref, prior = load("walk-forward"), load("entries")
    names = universe()
    if (
        ref["universe"] != names
        or prior["excluded"]
        or any(r["through"] != str(through) for r in (ref, prior))
    ):
        raise ValueError("Reference mismatch")
    days = [
        date.fromisoformat(row["date"])
        for row in ref["results"]["strength"][ref["training_size"] :]
        if row["date"] not in ref["excluded_incomplete"]
    ]
    if days != sorted(set(days)) or not days or len(days) != prior["eligible"]:
        raise ValueError("Invalid dates")
    data, errors = read_days(names)
    if errors:
        raise ValueError("Missing history")
    tape = {s: minutes(s, days) for s in names}
    pins = json.loads(
        (ROOT / "runtime" / "stock_sector_classifications.json").read_text(encoding="utf-8")
    )["symbols"]
    for prefix in ("recovery", "entry-bars"):
        overlay(STATE / f"{prefix}-{through}", tape, days, pins)
    extra = {s: {} for s in names}
    overlay(STATE / f"fill-bars-{through}", extra, days, pins)
    for symbol, rows in extra.items():
        for stamp, bar in rows.items():
            tape[symbol].setdefault(stamp, bar)
    results, totals, missing = {}, {}, {}
    for name, rule in [("strength", strength), ("sweep", sweep), ("pullback", pullback)]:
        for lag in LAGS:
            key = f"{name}_{lag}"
            group = results[key] = {k: [] for k in METHODS}
            old = prior["results"][key]
            if [date.fromisoformat(x["date"]) for x in old] != days:
                raise ValueError("Unpaired reference")
            for day, row in zip(days, old):
                series = {s: data[day][s] for s in ref["baskets"][str(day)]}
                event = first(series, day, rule, lag)
                sig = row["signals"][0] if row["signals"] else None
                if bool(event) != bool(sig):
                    raise ValueError(f"Signal changed: {key} {day}")
                if event:
                    at, plan, high = event
                    start = at + lag * MINUTE
                    if (plan.symbol, at.strftime("%H:%M"), start.strftime("%H:%M")) != (
                        sig["symbol"],
                        sig["signal"],
                        sig["eligible"],
                    ):
                        raise ValueError(f"Changed plan: {key} {day}")
                for kind in METHODS:
                    trade = None
                    if event:
                        try:
                            trade = trial(kind, plan, high, start, tape[plan.symbol], closing(day))
                        except ValueError as exc:
                            missing.setdefault(str(day), {})[f"{key}_{kind}"] = str(exc)
                            continue
                        if kind == "limit":
                            expected = next(
                                (t for t in row["trades"] if t["symbol"] == plan.symbol), None
                            )
                            if trade != expected:
                                raise ValueError(f"Limit mismatch: {key} {day}")
                    trades = [trade] if trade else []
                    group[kind].append(
                        dict(
                            date=str(day),
                            symbol=sig["symbol"] if sig else None,
                            signal=sig["signal"] if sig else None,
                            trades=trades,
                            **score(trades),
                        )
                    )
    matched = [str(d) for d in days if str(d) not in missing]
    if not matched:
        raise ValueError("No matched dates")
    for key, group in results.items():
        totals[key] = {}
        for kind, rows in group.items():
            paired = [r for r in rows if r["date"] not in missing]
            if [r["date"] for r in paired] != matched:
                raise ValueError("Unpaired executions")
            group[kind] = paired
            totals[key][kind] = summary(paired) | sensitivity(paired)
    report = dict(
        excluded=missing,
        sessions=len(matched),
        mode="Historical first signal only; USD cents",
        through=str(through),
        totals=totals,
        results=results,
    )
    publish(STATE / f"fills-{through}.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    for key, group in compare(args.through)["totals"].items():
        print(
            key,
            {
                k: (v["wins"], v["count"], v["net"], v["stressed_net"], v["without_two_best"])
                for k, v in group.items()
            },
        )
