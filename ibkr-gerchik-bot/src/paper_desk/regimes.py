"""Q1 2026 fixed opening gate. Retrospective, no order routing."""

import argparse
from collections import defaultdict
from datetime import date, datetime
import json

from .engine import Bar, ET, closing, contiguous
from .entries import vwap
from .holdout import SOURCE, aggregate, fetch, sessions
from .market import ROOT, STATE, WATCH, publish, universe
from .minutes import paired, simulate
from .replay import score
from .walk_forward import MIN_BASKET, strength

START, STOP = date(2026, 1, 1), date(2026, 4, 1)
DIR = STATE / "regimes-q1-2026"
INDEXES = ("SPY", "QQQ")


def classify(indexes, basket, sectors, at):
    if at != at.replace(hour=10, minute=5, second=0, microsecond=0) or len(basket) < MIN_BASKET:
        raise ValueError("Invalid opening decision")
    checks = {}
    for s in INDEXES:
        bars = indexes.get(s, [])[:7]
        if not contiguous(bars, at):
            raise ValueError("Incomplete benchmark")
        price = bars[-1].close
        displacement = price - bars[0].open
        path = sum(
            abs(b.close - b.open if i == 0 else b.close - bars[i - 1].close) for i, b in enumerate(bars)
        )
        checks[s] = dict(
            bullish=displacement > 0 and price > vwap(bars),
            trend=2 * abs(displacement) >= path and path > 0,
            range_bp=round(
                10000 * (max(b.high for b in bars) - min(b.low for b in bars)) / bars[0].open, 2
            ),
        )
    groups = defaultdict(list)
    for s, r in basket.items():
        if not contiguous(r[:7], at) or not sectors.get(s):
            raise ValueError("Incomplete opening sector data")
        groups[sectors[s]].append(r[6].close > r[0].open)
    up = sum(sum(v) for v in groups.values())
    sectors_up = sum(2 * sum(v) > len(v) for v in groups.values())
    direction = all(x["bullish"] for x in checks.values())
    breadth = 5 * up >= 3 * len(basket)
    allow = direction and breadth and 2 * sectors_up > len(groups)
    return dict(
        allow=allow,
        direction=direction,
        breadth=breadth,
        up=up,
        stocks=len(basket),
        sectors_up=sectors_up,
        sectors=len(groups),
        benchmarks=checks,
    )


def study(download=False):
    if universe() != sorted(WATCH):
        raise ValueError("Pilot changed")
    meta = json.loads(
        (ROOT / "runtime" / "stock_sector_classifications.json").read_text(encoding="utf-8")
    )["symbols"]
    if download:
        fetch(meta, start=START, stop=STOP, directory=DIR, benchmarks=INDEXES)
    days = sessions(START, STOP)
    data = {d: {} for d in days}
    tape = {}
    ids = set()
    for s in [*INDEXES, *WATCH]:
        raw = json.loads((DIR / f"{s}.json").read_text(encoding="utf-8"))
        cid = raw["con_id"]
        if (
            raw["symbol"] != s
            or raw["source"] != SOURCE
            or type(cid) != int
            or cid <= 0
            or cid in ids
            or (s in WATCH and cid != meta[s]["con_id"])
        ):
            raise ValueError("Invalid source")
        ids.add(cid)
        tape[s] = {}
        grouped = defaultdict(list)
        for stamp, *values in raw["bars"]:
            t = datetime.fromisoformat(stamp)
            if t.utcoffset() is None:
                raise ValueError("Naive bar")
            at = t.astimezone(ET)
            d = at.date()
            if (
                d not in data
                or not closing(d).replace(hour=9, minute=30) <= at < closing(d)
                or at.second
                or at.microsecond
            ):
                raise ValueError("Unexpected timestamp")
            b = Bar(at, *values)
            grouped[d].append(b)
            tape[s][at] = b
        for d in days:
            data[d][s] = aggregate(grouped[d])
    labels = {}
    excluded = {}
    results = defaultdict(list)
    sectors = {s: meta[s]["sector"] for s in WATCH}
    for d, series in data.items():
        at = closing(d).replace(hour=10, minute=5)
        basket = {s: series[s] for s in WATCH if contiguous(series[s][:7], at)}
        if len(basket) < MIN_BASKET or not all(contiguous(series[s][:7], at) for s in INDEXES):
            excluded[str(d)] = "Missing opening evidence"
            continue
        state = classify(series, basket, sectors, at)
        labels[str(d)] = state
        for lag in (2, 5):
            base = simulate(basket, tape, d, lag, strength)
            cash = dict(date=str(d), attempts=0, signals=[], trades=[], missing=None, **score([]))
            for k in ("control", "direction", "breadth", "allow"):
                results[f"{k}_{lag}"].append(base if k == "control" or state[k] else cash)
    if not results:
        raise ValueError("No comparable sessions")
    totals, gaps = paired(results)
    report = dict(
        mode="Historical only, USD cents",
        scheduled=len(days),
        minutes=sum(map(len, tape.values())),
        excluded=excluded | gaps,
        labels=labels,
        sectors=sectors,
        results=results,
        totals=totals,
    )
    publish(STATE / "regimes-q1-2026.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true")
    try:
        report = study(parser.parse_args().fetch)
    except Exception as exc:
        parser.exit(1, f"Blocked: {exc if type(exc) is ValueError else type(exc).__name__}\n")
    print({k: report[k] for k in ("scheduled", "minutes", "excluded", "totals")})
