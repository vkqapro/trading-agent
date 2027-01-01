"""Opening shortlist experiment. Uses cached data only, with one full bar of entry delay."""

from collections import defaultdict, deque
from datetime import date
import json
from statistics import median

from .engine import STEP, closing, contiguous, entry_window
from .holdout import sessions
from .market import STATE, WATCH, publish, read_days
from .monthly import monthly, TARGET, STRETCH
from .replay import replay_day, score, summary
from .walk_forward import strength, sensitivity, MIN_BASKET
from src.symbol_universe import load_stock_symbols


def shortlist(series, at, history):
    ranked = []
    liquid = []
    for s, rows in series.items():
        r = rows[:7]
        prior = [v for v in history.get(s, ()) if v is not None]
        if len(prior) < 5 or not contiguous(r, at):
            continue
        price = r[-1].close
        turnover = sum(b.close * b.volume for b in r)
        if price < 1000 or turnover < 1_000_000_000:
            continue
        volume = sum(b.volume for b in r)
        span = max(b.high for b in r) - min(b.low for b in r)
        impulse = (price - r[0].open) / max(span, 1)
        relative = min(5, volume / median(prior))
        ranked.append((-relative * impulse, s))
        liquid.append((-turnover, s))
    return tuple([s for _, s in sorted(items)[:24]] for items in (ranked, liquid))


def lagged(series, at, closed, used):
    decision = at - STEP
    if not entry_window(at) or not entry_window(decision):
        return []
    return strength(
        {s: [b for b in r if b.at < decision] for s, r in series.items()}, decision, closed, used
    )


def study():
    control = json.loads((STATE / "universe-q4-2026.json").read_text(encoding="utf-8"))
    names = sorted(set(load_stock_symbols()))
    if names != control["configured"] or WATCH != control["pilot"]:
        raise ValueError("Universe changed")
    dates = sessions(date(2026, 9, 15), date(2027, 1, 1))
    data = {d: {} for d in dates}
    for i in range(0, len(names), 20):
        batch, errors = read_days(names[i : i + 20])
        if errors:
            raise ValueError(f"Input errors: {errors}")
        for d in dates:
            data[d].update(batch.get(d, {}))
    history = defaultdict(lambda: deque(maxlen=10))
    lists = {}
    results = defaultdict(list)
    for d, series in data.items():
        at = closing(d).replace(hour=10, minute=5)
        valid = {s: r for s, r in series.items() if contiguous(r[:7], at)}
        if d.month >= 10:
            if sorted(valid) != control["opening_symbols"][str(d)]:
                raise ValueError(f"Opening basket changed on {d}")
            ranked, liquid = shortlist(valid, at, history)
            groups = {"ranked": ranked, "liquid": liquid, "pilot": [s for s in WATCH if s in valid]}
            lists[str(d)] = groups
            for label, stocks in groups.items():
                rows = {s: series[s] for s in stocks}
                for model, rule in [("next", strength), ("delay", lagged)]:
                    if len(rows) < MIN_BASKET:
                        row = dict(
                            date=str(d), symbols=len(rows), attempts=0, trades=[], **score([], False)
                        )
                    else:
                        row = replay_day(rows, d, scanner=rule)
                    results[f"{label}_{model}"].append(row)
        for s in names:
            history[s].append(sum(b.volume for b in valid[s][:7]) if s in valid else None)
    if results["pilot_next"] != control["results"]["pilot_strength"]:
        raise ValueError("Pilot replay changed")
    excluded = sorted({r["date"] for rows in results.values() for r in rows if r["net"] is None})
    totals = {}
    for k, rows in results.items():
        matched = [r for r in rows if r["date"] not in excluded]
        totals[k] = summary(matched) | sensitivity(matched)
    report = dict(
        mode="Historical only, USD cents; next bar and one extra bar delay",
        target=TARGET,
        stretch=STRETCH,
        configured=names,
        shortlists=lists,
        excluded_from_paired=excluded,
        paired=totals,
        monthly={k: monthly(v) for k, v in results.items()},
        results=results,
    )
    publish(STATE / "selection-q4-2026.json", report)
    return report


if __name__ == "__main__":
    r = study()
    print(r["excluded_from_paired"])
    for k, v in r["paired"].items():
        print(k, v, [m["net"] for m in r["monthly"][k].values()])
