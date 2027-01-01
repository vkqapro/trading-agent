"""Research only. Prior 20-session levels, then closed intraday confirmations."""

import csv
import json
from collections import defaultdict
from datetime import date
from statistics import median

from src.symbol_universe import load_stock_symbols
from .engine import Bar, CAPITAL, MAX_ATTEMPTS, STEP, budget, closing, contiguous, entry_window, size
from .holdout import sessions
from .market import BARS, STATE, cents, publish, read_days
from .monthly import monthly, STRETCH, TARGET
from .replay import replay_day, summary
from .walk_forward import sensitivity


def daily(symbol, dates):
    out = {}
    with (BARS / f"{symbol}__daily.csv").open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            d = date.fromisoformat(row["date"][:10])
            if d not in dates:
                continue
            if d in out:
                raise ValueError(f"Duplicate day {symbol} {d}")
            out[d] = Bar(
                closing(d),
                *(cents(row[k]) for k in ("open", "high", "low", "close")),
                int(float(row["volume"])),
            )
    return out


def setup(rows, prior):
    if len(prior) != 20 or sorted(set(prior)) != list(prior) or any(d not in rows for d in prior):
        return None
    bars = [rows[d] for d in prior]
    if any(
        b.volume <= 0 or not 0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
        for b in bars
    ):
        return None
    typical = median(b.high - b.low for b in bars)
    turnover = median(b.volume * b.close for b in bars)
    last = bars[-1]
    if last.close < 1000 or not typical or turnover < 5_000_000_000:
        return None
    return dict(
        high=max(b.high for b in bars),
        low=min(b.low for b in bars),
        span=typical,
        narrow=2 * (last.high - last.low) <= typical,
        close=last.close,
    )


def scanner(levels, kind, lag):
    if kind not in ("reclaim", "breakout") or lag not in (0, 1):
        raise ValueError("Unknown experiment")

    def picks(series, at, closed, used):
        stamp = at - lag * STEP
        if not entry_window(stamp) or not entry_window(at) or len(used) >= MAX_ATTEMPTS:
            return []
        choices = []
        for s, rows in series.items():
            if s in used or s not in levels:
                continue
            bars = rows[:-1] if lag else rows
            if not contiguous(bars, stamp):
                continue
            level = levels[s]
            prev, b = bars[-2:]
            if b.close <= b.open or b.volume * b.close < 100_000_000:
                continue
            if kind == "reclaim":
                if not (b.low < level["low"] < b.close and prev.close >= level["low"]):
                    continue
            elif not (level["narrow"] and prev.close <= level["high"] < b.close):
                continue
            rel = 6 * b.volume / sum(x.volume for x in bars[-7:-1])
            entry, stop = b.close + 1, b.low - 1
            if rel < 1.2 or not 0.002 <= (entry - stop) / entry <= 0.012:
                continue
            plan = size(s, entry, stop, budget(closed), CAPITAL + min(0, sum(closed)))
            if plan:
                choices.append((-rel, s, plan))
        return [p for _, _, p in sorted(choices)]

    return picks


def study():
    control = json.loads((STATE / "universe-q4-2026.json").read_text(encoding="utf-8"))
    names = sorted(set(load_stock_symbols()))
    if names != control["configured"]:
        raise ValueError("Universe changed")
    calendar = sessions(date(2026, 8, 1), date(2027, 1, 1))
    dates = [d for d in calendar if d.month >= 10]
    history = {s: daily(s, set(calendar)) for s in names}
    data = {d: {} for d in dates}
    for i in range(0, len(names), 20):
        batch, errors = read_days(names[i : i + 20])
        if errors:
            raise ValueError(f"Intraday errors: {errors}")
        for d in dates:
            data[d].update(batch.get(d, {}))
    evidence = {}
    results = defaultdict(list)
    for d, series in data.items():
        i = calendar.index(d)
        prior = calendar[i - 20 : i]
        at = closing(d).replace(hour=10, minute=5)
        valid = {s: r for s, r in series.items() if contiguous(r[:7], at)}
        if sorted(valid) != control["opening_symbols"][str(d)]:
            raise ValueError(f"Opening coverage changed on {d}")
        levels = {s: level for s in names if (level := setup(history[s], prior))}
        if not levels or not valid:
            raise ValueError(f"No usable data on {d}")
        evidence[str(d)] = dict(through=str(prior[-1]), liquid=len(levels), lists={})
        for kind, key in [("reclaim", "low"), ("breakout", "high")]:
            candidates = [s for s in valid if s in levels and (kind == "reclaim" or levels[s]["narrow"])]

            def distance(s):
                return abs(valid[s][6].close - levels[s][key]) / levels[s]["span"], s

            selected = sorted(candidates, key=distance)[:24]
            evidence[str(d)]["lists"][kind] = {s: levels[s] for s in selected}
            for lag in (0, 1):
                row = replay_day({s: valid[s] for s in selected}, d, scanner=scanner(levels, kind, lag))
                results[f"{kind}_{lag}"].append(row)
    excluded = sorted({r["date"] for rows in results.values() for r in rows if r["net"] is None})
    totals = {}
    for k, rows in results.items():
        paired = [r for r in rows if r["date"] not in excluded]
        totals[k] = summary(paired) | sensitivity(paired)
    report = dict(
        mode="Historical only; USD cents; lag in five-minute bars",
        target=TARGET,
        stretch=STRETCH,
        configured=names,
        openings=evidence,
        excluded_from_paired=excluded,
        paired=totals,
        monthly={k: monthly(v) for k, v in results.items()},
        results=results,
    )
    publish(STATE / "levels-q4-2026.json", report)
    return report


if __name__ == "__main__":
    r = study()
    print(r["excluded_from_paired"])
    for key, stats in r["paired"].items():
        print(key, stats, r["monthly"][key])
