"""Separate read-only IBKR minute backfill and matched historical replay. Offline by default."""

import argparse
from datetime import date, datetime
import json
import logging

from .engine import Bar, ET, closing
from .market import ROOT, STATE, cents, publish, universe, read_days
from .minutes import MINUTE, DELAYS, minutes, paired, simulate
from .replay import replay_day
from .walk_forward import strength


def requests_for(missing, through, names):
    requests = set()
    for key, gaps in missing.items():
        day = date.fromisoformat(key)
        for gap in gaps.values():
            symbol, stamp = gap.split()
            end = closing(day)
            at = datetime.strptime(f"{day} {stamp}", "%Y-%m-%d %H:%M").replace(tzinfo=ET)
            if (
                symbol not in names
                or day > through
                or not end
                or not end.replace(hour=9, minute=30) <= at < end
            ):
                raise ValueError("Invalid gap scope")
            requests.add((day, symbol))
    if not 1 <= len(requests) <= 24:
        raise ValueError("Expected 1 to 24 symbol-days")
    return sorted(requests)


def validate(day, rows):
    end = closing(day)
    if not end:
        raise ValueError("Not a session")
    start = end.replace(hour=9, minute=30)
    if len(rows) != (end - start) // MINUTE or any(
        b.at != start + i * MINUTE
        or b.volume <= 0
        or not 0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
        for i, b in enumerate(rows)
    ):
        raise ValueError(f"Incomplete or invalid minute history on {day}: {len(rows)} bars")
    return {b.at: b for b in rows}


def merge(cached, recovered):
    overlap = cached.keys() & recovered.keys()

    def prices(b):
        return b.open, b.high, b.low, b.close

    stats = dict(
        added=len(recovered) - len(overlap),
        overlap=len(overlap),
        price_conflicts=sum(prices(cached[t]) != prices(recovered[t]) for t in overlap),
        volume_conflicts=sum(cached[t].volume != recovered[t].volume for t in overlap),
    )
    return recovered | cached, cached | recovered, stats


def fetch(requests, directory):
    from .feed import IB, Stock, clock, pins, verify

    logging.disable(logging.CRITICAL)
    meta = json.loads(
        (ROOT / "runtime" / "stock_sector_classifications.json").read_text(encoding="utf-8")
    )
    contracts = pins(meta["symbols"], universe())
    todo = [(d, s) for d, s in requests if not (directory / f"{d}-{s}.json").exists()]
    if not todo:
        return
    ib = IB()
    ib.RequestTimeout = 15
    ib.RaiseRequestErrors = True
    try:
        ib.connect("127.0.0.1", 7497, clientId=122, readonly=True, timeout=5)
        verify(ib, clock)
        for day, s in todo:
            end = closing(day)
            if end >= clock() or not ib.isConnected():
                raise ValueError("Need completed session and Paper connection")
            data = ib.reqHistoricalData(
                Stock(s, "SMART", "USD", conId=contracts[s]),
                endDateTime=end,
                durationStr="1 D",
                barSizeSetting="1 min",
                whatToShow="TRADES",
                useRTH=True,
                formatDate=2,
                keepUpToDate=False,
                timeout=12,
            )
            rows = [
                Bar(
                    b.date.astimezone(ET),
                    cents(b.open),
                    cents(b.high),
                    cents(b.low),
                    cents(b.close),
                    int(b.volume),
                )
                for b in data
                if b.date.utcoffset() is not None and b.date.astimezone(ET).date() == day
            ]
            validate(day, rows)
            publish(
                directory / f"{day}-{s}.json",
                dict(
                    symbol=s,
                    day=str(day),
                    con_id=contracts[s],
                    fetched=clock().isoformat(),
                    source="IBKR RTH TRADES 1 min",
                    bars=[[b.at.isoformat(), b.open, b.high, b.low, b.close, b.volume] for b in rows],
                ),
            )
            print(day, s, len(rows), flush=True)
            ib.sleep(1.1)
        verify(ib, clock)
    finally:
        ib.disconnect()


def study(through, download=False):
    original = json.loads((STATE / f"minutes-{through}.json").read_text(encoding="utf-8"))
    ref = json.loads((STATE / f"walk-forward-{through}.json").read_text(encoding="utf-8"))
    if (
        ref["universe"] != universe()
        or original["through"] != str(through)
        or ref["through"] != str(through)
    ):
        raise ValueError("Reference changed")
    days = {
        date.fromisoformat(d["date"]): d
        for d in ref["results"]["strength"][ref["training_size"] :]
        if d["date"] not in ref["excluded_incomplete"]
    }
    requests = requests_for(original["missing_minutes"], through, ref["universe"])
    directory = STATE / f"recovery-{through}"
    if download:
        fetch(requests, directory)
    data, errors = read_days(ref["universe"])
    if errors:
        raise ValueError("Five-minute read failure")
    local = {s: minutes(s, days) for s in ref["universe"]}
    filled, direct, audit = local.copy(), local.copy(), {}
    meta = json.loads(
        (ROOT / "runtime" / "stock_sector_classifications.json").read_text(encoding="utf-8")
    )
    for d, s in requests:
        key = f"{d}-{s}"
        raw = json.loads((directory / f"{key}.json").read_text(encoding="utf-8"))
        if (
            raw["day"] != str(d)
            or raw["symbol"] != s
            or raw["source"] != "IBKR RTH TRADES 1 min"
            or raw["con_id"] != meta["symbols"][s]["con_id"]
        ):
            raise ValueError("Mismatched history")
        rows = validate(
            d, [Bar(datetime.fromisoformat(t).astimezone(ET), *values) for t, *values in raw["bars"]]
        )
        filled[s], _, audit[key] = merge(filled[s], rows)
        direct[s] = direct[s] | rows
    models = {"gaps_only": filled, "whole_sessions": direct}
    results = {name: {str(lag): [] for lag in DELAYS} for name in models}
    for i, (day, old) in enumerate(days.items()):
        series = {s: data[day][s] for s in ref["baskets"][str(day)]}
        if replay_day(series, day, scanner=strength) != old:
            raise ValueError(f"Five-minute reference changed on {day}")
        for lag in DELAYS:
            k = str(lag)
            baseline = simulate(series, local, day, lag)
            if baseline != original["results"][k][i]:
                raise ValueError(f"Minute reference changed on {day}")
            for name, tape in models.items():
                result = (
                    simulate(series, tape, day, lag)
                    if str(day) in original["missing_minutes"]
                    else baseline
                )
                results[name][k].append(result)
    totals = {}
    for name, model in results.items():
        totals[name], missing = paired(model)
        if missing or len(days) != original["eligible"]:
            raise ValueError(f"Unresolved dates: {missing}")
    report = dict(
        through=str(through),
        mode="Historical simulation only, USD cents",
        sessions=len(days),
        audit=audit,
        totals=totals,
        results=results,
        excluded_before=ref["excluded_incomplete"],
    )
    publish(STATE / f"recovered-{through}.json", report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", required=True, type=date.fromisoformat)
    parser.add_argument("--fetch", action="store_true")
    args = parser.parse_args()
    try:
        report = study(args.through, args.fetch)
    except Exception as exc:
        parser.exit(1, f"Blocked: {exc if type(exc) is ValueError else type(exc).__name__}\n")
    print(json.dumps(dict(audit=report["audit"], totals=report["totals"])))
