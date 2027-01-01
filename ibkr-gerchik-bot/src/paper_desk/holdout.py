"""Fixed April/May 2026 historical replication, current pilot universe. Offline by default."""

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta
import json
import logging

from .engine import Bar, ET, closing, contiguous
from .market import ROOT, STATE, WATCH, cents, publish, universe
from .minutes import MINUTE, paired, simulate
from .walk_forward import MIN_BASKET, strength

START = date(2026, 4, 1)
STOP = date(2026, 6, 1)
DIR = STATE / "spring-2026"
SOURCE = "IBKR RTH TRADES 1 min"


def sessions(start=START, stop=STOP):
    return [
        start + timedelta(days=i)
        for i in range((stop - start).days)
        if closing(start + timedelta(days=i))
    ]


def aggregate(rows):
    out = []
    start = rows[0].at.replace(hour=9, minute=30, second=0, microsecond=0) if rows else None
    if any(a.at >= b.at for a, b in zip(rows, rows[1:])):
        raise ValueError("Ambiguous minutes")
    for i, b in enumerate(rows):
        if (
            b.at != start + i * MINUTE
            or b.volume <= 0
            or not 0 < b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high
        ):
            break
        if i % 5 == 4:
            r = rows[i - 4 : i + 1]
            out.append(
                Bar(
                    r[0].at,
                    r[0].open,
                    max(x.high for x in r),
                    min(x.low for x in r),
                    b.close,
                    sum(x.volume for x in r),
                )
            )
    return out


def regime(series):
    up = sum(r[6].close > r[0].open for r in series.values())
    return "up" if 5 * up >= 3 * len(series) else "down" if 5 * up <= 2 * len(series) else "mixed"


def month_chunks(ib, contract, start, months):
    bars = []
    lower = datetime(start.year, start.month, 1, tzinfo=ET)
    for offset in range(months):
        years, month = divmod(start.month + offset, 12)
        end = datetime(start.year + years, month + 1, 1, tzinfo=ET)
        if offset:
            ib.sleep(1.1)
        part = ib.reqHistoricalData(
            contract,
            endDateTime=end,
            durationStr="1 M",
            barSizeSetting="1 min",
            whatToShow="TRADES",
            useRTH=True,
            formatDate=2,
            keepUpToDate=False,
            timeout=60,
        )
        # A 1 M request can extend into the preceding month on weekends.
        part = [b for b in part if lower <= b.date < end]
        if not part:
            raise ValueError(f"Empty monthly history ending {end.date()}")
        bars.extend(part)
        lower = end
    return bars


def fetch(meta, *, start=START, stop=STOP, directory=DIR, benchmarks=()):
    from .feed import IB, Stock, clock, pins, verify

    logging.disable(logging.CRITICAL)
    ids = pins(meta, WATCH)
    dates = sessions(start, stop)
    months = (stop.year - start.year) * 12 + stop.month - start.month
    if not 1 <= months <= 3 or start.day != 1 or stop.day != 1 or closing(dates[-1]) >= clock():
        raise ValueError("Expected closed historical months")
    ib = IB()
    ib.RequestTimeout = 65
    ib.RaiseRequestErrors = True
    try:
        ib.connect("127.0.0.1", 7497, clientId=122, readonly=True, timeout=5)
        verify(ib, clock)
        for s in benchmarks:
            if s not in ("SPY", "QQQ"):
                raise ValueError("Unknown benchmark")
            matches = ib.qualifyContracts(Stock(s, "SMART", "USD"))
            if len(matches) != 1:
                raise ValueError("Ambiguous benchmark")
            c = matches[0]
            if (
                (c.symbol, c.secType, c.currency, c.exchange) != (s, "STK", "USD", "SMART")
                or c.conId <= 0
                or c.conId in ids.values()
            ):
                raise ValueError("Invalid benchmark")
            ids[s] = c.conId
        for s in [*benchmarks, *WATCH]:
            path = directory / f"{s}.json"
            if path.exists():
                if json.loads(path.read_text(encoding="utf-8"))["con_id"] != ids[s]:
                    raise ValueError("Contract changed")
                continue
            bars = month_chunks(ib, Stock(s, "SMART", "USD", conId=ids[s]), start, months)
            rows: list[list] = []
            for b in bars:
                if b.date.utcoffset() is None:
                    raise ValueError("Naive bar")
                at = b.date.astimezone(ET)
                if start <= at.date() < stop:
                    rows.append(
                        [
                            at.isoformat(),
                            cents(b.open),
                            cents(b.high),
                            cents(b.low),
                            cents(b.close),
                            int(b.volume),
                        ]
                    )
            if {r[0][:10] for r in rows} != {str(d) for d in dates} or any(
                a[0] >= b[0] for a, b in zip(rows, rows[1:])
            ):
                raise ValueError(f"{s}: incomplete interval, {len(rows)} rows")
            publish(
                path,
                dict(symbol=s, con_id=ids[s], source=SOURCE, fetched=clock().isoformat(), bars=rows),
            )
            print(s, len(rows), flush=True)
            ib.sleep(1.1)
        verify(ib, clock)
    finally:
        ib.disconnect()


def once(series, at, closed, used):
    return [] if used else strength(series, at, closed, used)


def study(download=False, *, flexible=False):
    if universe() != sorted(WATCH):
        raise ValueError("Pilot changed")
    meta = json.loads(
        (ROOT / "runtime" / "stock_sector_classifications.json").read_text(encoding="utf-8")
    )["symbols"]
    if download:
        fetch(meta)
    days = sessions()
    data = {d: {} for d in days}
    tape = {}
    for s in WATCH:
        raw = json.loads((DIR / f"{s}.json").read_text(encoding="utf-8"))
        if (raw["symbol"], raw["source"], raw["con_id"]) != (s, SOURCE, meta[s]["con_id"]):
            raise ValueError("Invalid provenance")
        grouped = defaultdict(list)
        tape[s] = {}
        for stamp, *values in raw["bars"]:
            t = datetime.fromisoformat(stamp)
            if t.utcoffset() is None:
                raise ValueError("Missing timezone")
            at = t.astimezone(ET)
            d = at.date()
            if (
                d not in data
                or not closing(d).replace(hour=9, minute=30) <= at < closing(d)
                or at.second
                or at.microsecond
            ):
                raise ValueError("Unexpected timestamp")
            bar = Bar(at, *values)
            grouped[d].append(bar)
            tape[s][at] = bar
        for d in days:
            data[d][s] = aggregate(grouped[d])
    results = defaultdict(list)
    excluded = {}
    regimes = {}
    for day, series in data.items():
        at = closing(day).replace(hour=10, minute=5)
        series = {s: r for s, r in series.items() if contiguous(r[:7], at)}
        if len(series) < (MIN_BASKET if flexible else len(WATCH)):
            excluded[str(day)] = "Incomplete opening basket"
            continue
        regimes[str(day)] = regime(series)
        for lag in (2, 5):
            for name, rule in [("once", once), ("repeat", strength)]:
                row = simulate(series, tape, day, lag, rule)
                results[f"{name}_{lag}"].append(row)
    if not results:
        raise ValueError("No usable opening baskets")
    totals, gaps = paired(results)
    by_regime = {}
    for label in ("up", "mixed", "down"):
        subset = {k: [r for r in rows if regimes[r["date"]] == label] for k, rows in results.items()}
        by_regime[label] = paired(subset)[0]
    report = dict(
        mode="Historical replication, USD cents",
        flexible=flexible,
        universe=WATCH,
        scheduled=len(days),
        excluded=excluded | gaps,
        minutes=sum(map(len, tape.values())),
        regimes=regimes,
        by_regime=by_regime,
        results=results,
        totals=totals,
    )
    publish(STATE / ("spring-flexible-2026.json" if flexible else "spring-2026.json"), report)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--flexible", action="store_true")
    args = parser.parse_args()
    try:
        r = study(args.fetch, flexible=args.flexible)
    except Exception as exc:
        parser.exit(1, f"Blocked: {exc if type(exc) is ValueError else type(exc).__name__}\n")
    print({k: r[k] for k in ("scheduled", "excluded", "minutes", "totals")})
