"""Offline liquid-peer acceleration: compare a disjoint candidate basket with opening liquidity leaders."""
import argparse
from datetime import date, timedelta
from itertools import product
from pathlib import Path
from statistics import median

from src.symbol_universe import load_stock_symbols
from .capacity import audit
from .engine import CAPITAL, MAX_ATTEMPTS, STEP, budget, closing, contiguous, entry_window, scan, size
from .market import publish, read_days
from .replay import replay_day, score, summary

LEADERS = 32
LEADER_MIN = 24
CANDIDATES = 96
CANDIDATE_MIN = 64


def opening_baskets(series, at):
    ranks = []
    for sym, bars in series.items():
        head = bars[:7]
        if contiguous(head, at) and head[-1].close >= 1000:
            turnover = sum(b.close * b.volume for b in head)
            if turnover >= 1_000_000_000:
                ranks.append((-turnover, sym))
    ordered = [sym for _, sym in sorted(ranks)]
    return ({s: series[s] for s in ordered[:LEADERS]},
            {s: series[s] for s in ordered[LEADERS:LEADERS + CANDIDATES]})


def bps(now, prior):
    return 10_000 * (now - prior) / prior


def moves(rows):
    close = [b.close for b in rows[-5:]]
    return bps(close[-2], close[-5]), bps(close[-1], close[-4]), bps(close[-1], close[-2])


def raw_signals(leaders, candidates, at):
    benches = [moves(rows) for rows in leaders.values() if contiguous(rows, at)]
    if len(benches) < LEADER_MIN:
        return None
    valid = {s: rows for s, rows in candidates.items() if contiguous(rows, at)}
    if len(valid) < CANDIDATE_MIN:
        return None
    early, middle, last = map(median, zip(*benches))
    if middle < 0:
        return []
    signals = []
    for symbol, rows in valid.items():
        prev, now, bar_return = moves(rows)
        bar = rows[-1]
        excess = bar_return - last
        turnover = bar.close * bar.volume
        if not (prev - early <= -15 and now - middle >= 15 and excess >= 25
                and bar.close > bar.open and turnover >= 100_000_000):
            continue
        entry, stop = bar.close + 1, min(b.low for b in rows[-3:]) - 1
        if entry * 2 <= (entry - stop) * 1000 <= entry * 12:
            signals.append((symbol, entry, stop, excess, turnover))
    return signals


def scanner(precomputed, delay, ranking):
    def planned(history, at, closed, used):
        if not entry_window(at) or len(used) >= MAX_ATTEMPTS or len(history) < CANDIDATE_MIN:
            return []
        picks = []
        for symbol, entry, stop, excess, turnover in precomputed.get(at - delay * STEP) or ():
            if symbol in used or symbol not in history:
                continue
            plan = size(symbol, entry, stop, budget(closed), CAPITAL + min(0, sum(closed)))
            bars = history[symbol]
            if (not plan or not contiguous(bars, at)
                    or (delay and (bars[-1].low <= stop or bars[-1].high >= plan.target))):
                continue
            picks.append((-(excess if ranking == "excess" else turnover), symbol, plan))
        return [p for _, _, p in sorted(picks)]

    return planned


def compare(data, dates):
    arms = {(delay, rank): f"peer_{rank}_delay{delay}" for delay, rank in product((0, 1), ("excess", "turnover"))}
    rows = {name: [] for name in ("baseline", *arms.values())}
    coverage = {}
    for day in dates:
        end = closing(day)
        at = end.replace(hour=10, minute=5)
        leader, candidate = opening_baskets(data.get(day, {}), at)
        key = day.isoformat()
        coverage[key] = dict(leaders=len(leader), candidates=len(candidate), raw_signals=0, unobserved_slots=0)
        if len(leader) < LEADERS or len(candidate) < CANDIDATE_MIN:
            for arm in rows.values():
                arm.append(dict(date=key, trades=[], symbols=len(candidate), attempts=0, **score([], False)))
            continue
        precomputed = {}
        i = 7
        while entry_window(at):
            precomputed[at] = raw_signals({s: bars[:i] for s, bars in leader.items()},
                                          {s: bars[:i] for s, bars in candidate.items()}, at)
            i += 1
            at += STEP
        coverage[key]["raw_signals"] = sum(len(v) for v in precomputed.values() if v is not None)
        coverage[key]["unobserved_slots"] = sum(v is None for v in precomputed.values())
        if coverage[key]["unobserved_slots"]:
            for arm in rows.values():
                arm.append(dict(date=key, trades=[], symbols=len(candidate), attempts=0, **score([], False)))
            continue
        rows["baseline"].append(replay_day(candidate, day, scanner=scan))
        for (delay, rank), label in arms.items():
            rows[label].append(replay_day(candidate, day, scanner=scanner(precomputed, delay, rank)))
    excluded = {r["date"] for arm in rows.values() for r in arm if r["net"] is None}
    matched = {label: [r for r in arm if r["date"] not in excluded] for label, arm in rows.items()}
    comparable = {label: [dict(r, net=None) if r["date"] in excluded else r for r in arm]
                  for label, arm in rows.items()}
    return dict(mode="Retrospective OHLCV simulation; median liquid-peer proxy, not an index or untouched holdout",
                coverage=coverage, excluded_dates=sorted(excluded), results=comparable,
                summary={k: summary(v) for k, v in matched.items()}, capacity={k: audit(v) for k, v in comparable.items()})


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args()
    start = date(2026, 10, 1)
    dates = [d for i in range(92) if closing(d := start + timedelta(days=i))]
    names = sorted(set(load_stock_symbols()))
    data = {day: {} for day in dates}
    file_errors = []
    for i in range(0, len(names), 24):
        batch, errors = read_days(names[i:i + 24])
        file_errors.extend(errors)
        for day in dates:
            data[day].update(batch.get(day, {}))
    report = compare(data, dates)
    report.update(universe=len(names), file_errors=file_errors)
    publish(args.out, report)
    print("configured", len(names), "scheduled", len(dates), "excluded", len(report["excluded_dates"]))
    for arm, row in report["summary"].items():
        print(arm, row, {m: (x["net"], x["all_targets"], x["verdict"]) for m, x in report["capacity"][arm].items()})


if __name__ == "__main__":
    main()
