"""Earlier-period replay of fixed resistance rules. No broker dependencies."""

from collections import defaultdict
from datetime import date
import json
from statistics import median

from src.symbol_universe import load_stock_symbols
from .engine import CAPITAL, STEP, budget, closing, contiguous, entry_window, size
from .holdout import sessions
from .levels import daily, setup, scanner
from .market import STATE, publish, read_days
from .monthly import monthly, TARGET, STRETCH
from .replay import replay_day, summary, score
from .walk_forward import sensitivity


def compressed(rows, prior):
    level = setup(rows, prior)
    if level is None:
        return None
    # Require each of the last three ranges to be <= 75% of the median.
    narrow = all(4 * (rows[d].high - rows[d].low) <= 3 * level["span"] for d in prior[-3:])
    return level | {"narrow": narrow}


def retest(levels, lag):
    trigger = scanner(levels, "breakout", 0)

    def picks(series, at, closed, used):
        stamp = at - lag * STEP
        if not entry_window(at) or not entry_window(stamp):
            return []
        current = {s: r[:-1] if lag else r for s, r in series.items()}
        previous = {s: r[:-1] for s, r in current.items() if contiguous(r, stamp)}
        plans = []
        for original in trigger(previous, stamp - STEP, closed, used):
            s = original.symbol
            b = current[s][-1]
            if not (original.stop < b.low <= levels[s]["high"] < b.close and b.close > b.open):
                continue
            entry, stop = b.close + 1, b.low - 1
            if not 0.002 <= (entry - stop) / entry <= 0.012:
                continue
            p = size(s, entry, stop, budget(closed), CAPITAL + min(0, sum(closed)))
            if p:
                plans.append(p)
        return plans

    return picks


def study():
    ref = json.loads((STATE / "levels-q4-2026.json").read_text(encoding="utf-8"))
    names = sorted(set(load_stock_symbols()))
    if names != ref["configured"]:
        raise ValueError("Universe changed")
    calendar = sessions(date(2026, 5, 1), date(2027, 1, 1))
    dates = [d for d in calendar if d.month >= 7]
    history = {s: daily(s, set(calendar)) for s in names}
    data = {d: {} for d in dates}
    for i in range(0, len(names), 20):
        batch, errors = read_days(names[i : i + 20])
        if errors:
            raise ValueError(f"Intraday errors: {errors}")
        for d in dates:
            data[d].update(batch.get(d, {}))
    results = defaultdict(list)
    openings = {}
    for d, series in data.items():
        at = closing(d).replace(hour=10, minute=5)
        valid = {s: r for s, r in series.items() if contiguous(r[:7], at)}
        i = calendar.index(d)
        prior = calendar[i - 20 : i]
        info = openings[str(d)] = dict(available=len(valid), through=str(prior[-1]))
        for key, rule in [("original", setup), ("three", compressed)]:
            levels = {s: l for s in valid if (l := rule(history[s], prior)) and l["narrow"]}
            selected = sorted(
                levels, key=lambda s: (abs(valid[s][6].close - levels[s]["high"]) / levels[s]["span"], s)
            )[:24]
            info[key] = selected
            rows = {s: valid[s] for s in selected}
            for lag in (0, 1):
                for label, method in [
                    ("break", scanner(levels, "breakout", lag)),
                    ("retest", retest(levels, lag)),
                ]:
                    if not valid:
                        day = dict(date=str(d), symbols=0, attempts=0, trades=[], **score([], False))
                    else:
                        day = replay_day(rows, d, scanner=method)
                    results[f"{key}_{label}_{lag}"].append(day)
    for lag in (0, 1):
        if [r for r in results[f"original_break_{lag}"] if r["date"] >= "2026-10-01"] != ref["results"][
            f"breakout_{lag}"
        ]:
            raise ValueError("Q4 baseline changed")
    quarters = {}
    for quarter, start, end in [("Q3", "2026-07", "2026-10"), ("Q4", "2026-10", "2027-01")]:
        groups = {k: [r for r in v if start <= r["date"] < end] for k, v in results.items()}
        excluded = sorted({r["date"] for rows in groups.values() for r in rows if r["net"] is None})
        stats = {}
        for k, rows in groups.items():
            matched = [r for r in rows if r["date"] not in excluded]
            stats[k] = summary(matched) | sensitivity(matched)
        quarters[quarter] = dict(excluded=excluded, paired=stats)
    coverage = {
        m: median(v["available"] for d, v in openings.items() if d.startswith(m))
        for m in sorted({d[:7] for d in openings})
    }
    report = dict(
        mode="Historical only; USD cents. Q3 earlier sample, Q4 reused.",
        target=TARGET,
        stretch=STRETCH,
        configured=names,
        openings=openings,
        median_coverage=coverage,
        quarters=quarters,
        monthly={k: monthly(v) for k, v in results.items()},
        results=results,
    )
    publish(STATE / "compression-h2-2026.json", report)
    return report


if __name__ == "__main__":
    r = study()
    print(r["median_coverage"])
    for q, g in r["quarters"].items():
        print(q, g["excluded"])
        for k, v in g["paired"].items():
            print(
                k,
                v["sessions"],
                v["count"],
                v["wins"],
                v["net"],
                v["stressed_net"],
                v["without_two_best"],
            )
