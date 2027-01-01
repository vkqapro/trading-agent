"""Fixed historical entry comparison. No execution or observer integration."""

import argparse
from datetime import date, datetime
import json

from .engine import Bar, CAPITAL, ET, MAX_ATTEMPTS, budget, contiguous, entry_window, size
from .market import ROOT, STATE, publish, read_days, universe
from .minutes import minutes, paired, simulate
from .recover import fetch, requests_for, validate
from .walk_forward import MIN_BASKET, strength

LAGS = (2, 5)


def vwap(rows):
    """Volume-weighted typical price proxy, not transaction VWAP."""
    return sum((b.high + b.low + b.close) * b.volume for b in rows) / (3 * sum(b.volume for b in rows))


def candidates(series, at, closed, used, *, trend):
    if not entry_window(at) or len(used) >= MAX_ATTEMPTS:
        return []
    valid = {s: r for s, r in series.items() if contiguous(r, at)}
    if len(valid) < MIN_BASKET:
        return []
    if trend and 5 * sum(r[-1].close > r[0].open for r in valid.values()) < 3 * len(valid):
        return []
    picks = []
    for s, r in valid.items():
        b = r[-1]
        if s in used or b.close <= b.open or b.close * b.volume < 100_000_000:
            continue
        relative = 6 * b.volume / sum(x.volume for x in r[-7:-1])
        if relative < 1.2:
            continue
        if trend:
            level = vwap(r[:-1])
            if not (
                level > vwap(r[:-4]) and r[-2].close > level and b.low <= level and b.close > r[-2].high
            ):
                continue
        else:
            floor = min(x.low for x in r[:6])
            if not (
                r[-2].close >= floor
                and b.low < floor < b.close
                and 3 * (b.close - b.low) >= 2 * (b.high - b.low)
            ):
                continue
        entry, stop = b.close + 1, b.low - 1
        if not 0.002 <= (entry - stop) / entry <= 0.012:
            continue
        plan = size(s, entry, stop, budget(closed), CAPITAL + min(0, sum(closed)))
        if plan:
            picks.append((-relative, s, plan))
    return [p for _, _, p in sorted(picks)]


def sweep(series, at, closed, used):
    return candidates(series, at, closed, used, trend=False)


def pullback(series, at, closed, used):
    return candidates(series, at, closed, used, trend=True)


def overlay(directory, tape, days, pins):
    for file in sorted(directory.glob("*.json")):
        raw = json.loads(file.read_text(encoding="utf-8"))
        day, s = date.fromisoformat(raw["day"]), raw["symbol"]
        if (
            day not in days
            or s not in tape
            or file.stem != f"{day}-{s}"
            or raw["source"] != "IBKR RTH TRADES 1 min"
            or raw["con_id"] != pins[s]["con_id"]
        ):
            raise ValueError("Invalid overlay identity")
        rows = []
        for stamp, *values in raw["bars"]:
            at = datetime.fromisoformat(stamp)
            if at.utcoffset() is None:
                raise ValueError("Missing timezone")
            rows.append(Bar(at.astimezone(ET), *values))
        tape[s].update(validate(day, rows))


def compare(through, download=False):
    def load(prefix):
        return json.loads((STATE / f"{prefix}-{through}.json").read_text(encoding="utf-8"))

    ref = load("walk-forward")
    control = load("recovered")
    names = universe()
    if names != ref["universe"] or any(r["through"] != str(through) for r in (ref, control)):
        raise ValueError("Reference changed")
    days = [date.fromisoformat(r["date"]) for r in control["results"]["whole_sessions"]["2"]]
    data, errors = read_days(names)
    if errors:
        raise ValueError("Missing five-minute input")
    tape = {s: minutes(s, days) for s in names}
    pins = json.loads(
        (ROOT / "runtime" / "stock_sector_classifications.json").read_text(encoding="utf-8")
    )["symbols"]
    overlay(STATE / f"recovery-{through}", tape, days, pins)
    extra = STATE / f"entry-bars-{through}"
    overlay(extra, tape, days, pins)
    rules = {"strength": strength, "sweep": sweep, "pullback": pullback}
    results = {f"{name}_{lag}": [] for name in rules for lag in LAGS}
    for i, d in enumerate(days):
        series = {s: data[d][s] for s in ref["baskets"][str(d)]}
        for name, rule in rules.items():
            for lag in LAGS:
                row = simulate(series, tape, d, lag, rule)
                if name == "strength" and row != control["results"]["whole_sessions"][str(lag)][i]:
                    raise ValueError(f"Strength reference changed on {d}")
                results[f"{name}_{lag}"].append(row)
    totals, missing = paired(results)
    if missing and download:
        jobs = requests_for(missing, through, names)
        fetch(jobs, extra)
        return compare(through)
    report = dict(
        mode="Historical comparison only; USD cents",
        through=str(through),
        delays_minutes=LAGS,
        eligible=len(days),
        excluded=missing,
        totals=totals,
        results=results,
    )
    prefix = "entries-partial" if missing else "entries"
    publish(STATE / f"{prefix}-{through}.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", required=True, type=date.fromisoformat)
    parser.add_argument("--fetch", action="store_true")
    args = parser.parse_args()
    try:
        report = compare(args.through, args.fetch)
    except Exception as exc:
        parser.exit(1, f"Blocked: {exc if type(exc) is ValueError else type(exc).__name__}\n")
    print(json.dumps({k: report[k] for k in ("eligible", "excluded", "totals")}))
