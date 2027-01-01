"""Q3 compression: fill missing candidate histories in isolated, resumable files."""

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime
import json
import logging

from src.symbol_universe import load_stock_symbols
from .engine import Bar, ET, STEP, closing, contiguous
from .holdout import sessions
from .levels import daily, scanner, setup
from .market import STATE, cents, publish, read_days
from .monthly import monthly
from .replay import replay_day, score, summary
from .walk_forward import sensitivity

DIR = STATE / "candidate-q3-2026"
SOURCE = "IBKR RTH TRADES 5 mins"


def complete(day, rows):
    end = closing(day)
    return bool(end and contiguous(rows, end))


def combine(day, cached, direct):
    if complete(day, cached):
        return cached, "cache"
    if complete(day, direct):
        return direct, "ibkr"
    return None, "missing"


def plan():
    names = sorted(set(load_stock_symbols()))
    ref = json.loads((STATE / "compression-h2-2026.json").read_text(encoding="utf-8"))
    if names != ref["configured"]:
        raise ValueError("Universe changed")
    calendar = sessions(date(2026, 5, 1), date(2026, 10, 1))
    levels = {d: {} for d in calendar if d.month >= 7}
    cached = defaultdict(dict)
    jobs = defaultdict(list)
    for s in names:
        h = daily(s, set(calendar))
        wanted = []
        for i, d in enumerate(calendar):
            if d in levels and (item := setup(h, calendar[i - 20 : i])) and item["narrow"]:
                levels[d][s] = item
                wanted.append(d)
        if not wanted:
            continue
        data, errors = read_days([s])
        if errors:
            raise ValueError("Invalid cache: " + s)
        for day in wanted:
            bars = data.get(day, {}).get(s, [])
            cached[day][s] = bars
            if not complete(day, bars):
                jobs[s].append(day)
    return levels, cached, jobs


def fetch(jobs, meta, limit):
    from .feed import IB, Stock, clock, pins, verify

    logging.disable(logging.CRITICAL)
    todo = [s for s in sorted(jobs) if not (DIR / f"{s}.json").exists()][:limit]
    if not todo:
        return
    names = [s for s in load_stock_symbols() if s != "BRKB"]
    broker = {s: "BF B" if s == "BFB" else s for s in names}
    by_symbol = pins({broker[s]: meta[s] for s in names}, list(broker.values()))
    ids = {s: by_symbol[broker[s]] for s in names}
    ib = IB()
    ib.RequestTimeout = 45
    ib.RaiseRequestErrors = True
    try:
        ib.connect("127.0.0.1", 7497, clientId=122, readonly=True, timeout=5)
        verify(ib, clock)
        for i, s in enumerate(todo):
            if s == "BRKB":
                if meta[s].get("note") != "BRKB is the local alias for BRK.B":
                    raise ValueError("Unknown alias")
                contracts = ib.qualifyContracts(Stock("BRK B", "SMART", "USD"))
                if len(contracts) != 1:
                    raise ValueError("Ambiguous share class")
                c = contracts[0]
                if (
                    (c.symbol, c.secType, c.currency, c.exchange) != ("BRK B", "STK", "USD", "SMART")
                    or c.conId <= 0
                    or c.conId in ids.values()
                ):
                    raise ValueError("Unexpected share class")
                ids[s] = c.conId
            else:
                c = Stock(broker[s], "SMART", "USD", conId=ids[s])
            days = jobs[s]
            if not ib.isConnected() or closing(days[-1]) >= clock():
                raise ValueError("Need completed sessions and connection")
            if i and i % 20 == 0:
                verify(ib, clock)
            duration = "1 W" if len(days) == 1 else f"{days[-1].month-days[0].month+1} M"
            bars = ib.reqHistoricalData(
                c,
                endDateTime=closing(days[-1]),
                durationStr=duration,
                barSizeSetting="5 mins",
                whatToShow="TRADES",
                useRTH=True,
                formatDate=2,
                keepUpToDate=False,
                timeout=40,
            )
            groups = defaultdict(list)
            for b in bars:
                if b.date.utcoffset() is None:
                    raise ValueError("Naive timestamp")
                at = b.date.astimezone(ET)
                if at.date() in days:
                    groups[str(at.date())].append(
                        [
                            at.isoformat(),
                            cents(b.open),
                            cents(b.high),
                            cents(b.low),
                            cents(b.close),
                            int(b.volume),
                        ]
                    )
            if not groups:
                raise ValueError("No candidate history for " + s)
            publish(
                DIR / f"{s}.json",
                dict(
                    source=SOURCE,
                    symbol=s,
                    broker_symbol=c.symbol,
                    con_id=ids[s],
                    fetched=clock().isoformat(),
                    bars=groups,
                ),
            )
            if (i + 1) % 20 == 0 or i + 1 == len(todo):
                print("Checkpoint", i + 1, len(todo), flush=True)
            ib.sleep(1.1)
        verify(ib, clock)
    finally:
        ib.disconnect()


def study(limit=0):
    levels, cached, jobs = plan()
    meta = json.loads((STATE.parent / "stock_sector_classifications.json").read_text(encoding="utf-8"))[
        "symbols"
    ]
    print(
        "Setups, missing, symbols:",
        sum(map(len, levels.values())),
        sum(map(len, jobs.values())),
        len(jobs),
        flush=True,
    )
    if limit:
        fetch(jobs, meta, limit)
    direct = defaultdict(dict)
    for s, days in jobs.items():
        path = DIR / f"{s}.json"
        if not path.exists():
            continue
        raw = json.loads(path.read_text(encoding="utf-8"))
        if (
            raw["source"] != SOURCE
            or raw["symbol"] != s
            or raw["broker_symbol"] != {"BRKB": "BRK B", "BFB": "BF B"}.get(s, s)
            or raw["con_id"] <= 0
            or (s != "BRKB" and raw["con_id"] != meta[s]["con_id"])
        ):
            raise ValueError("Bad contract evidence")
        for d in days:
            for stamp, *values in raw["bars"].get(str(d), []):
                at = datetime.fromisoformat(stamp)
                if at.utcoffset() is None:
                    raise ValueError("Naive bar")
                direct[d].setdefault(s, []).append(Bar(at.astimezone(ET), *values))
    results = defaultdict(list)
    provenance = {}
    counts = Counter()
    for d, candidates in levels.items():
        rows = {}
        available = {}
        unresolved = False
        at = closing(d).replace(hour=10, minute=5)
        sources = provenance[str(d)] = {}
        for s in candidates:
            bars, source = combine(d, cached[d][s], direct[d].get(s, []))
            sources[s] = source
            counts[source] += 1
            if bars:
                rows[s] = bars
            tape = bars or direct[d].get(s, [])
            start = at.replace(hour=9, minute=30)
            if len(tape) != (closing(d) - start) // STEP or any(
                b.at != start + i * STEP for i, b in enumerate(tape)
            ):
                unresolved = True
            elif contiguous(tape[:7], at):
                # Later zero volume disqualifies future signals via scanner.contiguous;
                # never discard the name at the open for a future bad bar.
                available[s] = tape
        ordered = sorted(
            rows,
            key=lambda s: (abs(rows[s][6].close - candidates[s]["high"]) / candidates[s]["span"], s),
        )[:24]
        for lag in (0, 1):
            if len(rows) != len(candidates):
                day = dict(date=str(d), symbols=len(rows), attempts=0, trades=[], **score([], False))
            else:
                day = replay_day(
                    {s: rows[s] for s in ordered}, d, scanner=scanner(candidates, "breakout", lag)
                )
            results[f"breakout_{lag}"].append(day)
            selected = sorted(
                available,
                key=lambda s: (
                    abs(available[s][6].close - candidates[s]["high"]) / candidates[s]["span"],
                    s,
                ),
            )[:24]
            if unresolved:
                observed = dict(
                    date=str(d), symbols=len(selected), attempts=0, trades=[], **score([], False)
                )
            else:
                observed = replay_day(
                    {s: available[s] for s in selected}, d, scanner=scanner(candidates, "breakout", lag)
                )
            results[f"opening_{lag}"].append(observed)
    report = dict(
        mode="Historical only; USD cents",
        sources=counts,
        provenance=provenance,
        results=results,
        totals={k: summary(v) | sensitivity(v) for k, v in results.items()},
        monthly={k: monthly(v) for k, v in results.items()},
    )
    publish(STATE / "backfill-q3-2026.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", type=int, default=0, choices=range(501), metavar="MAX_SYMBOLS")
    try:
        report = study(parser.parse_args().fetch)
    except Exception as exc:
        parser.exit(1, f"Blocked: {exc if type(exc) is ValueError else type(exc).__name__}\n")
    print(report["sources"], report["totals"])
