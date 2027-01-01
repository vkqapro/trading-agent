"""Read-only Paper TWS data path. No order API, worker, production config or cache writes."""

import argparse
from contextlib import closing as close_db
from datetime import datetime, timedelta
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
import sqlite3
import time

from ib_insync import IB, Stock

from .engine import Bar, ET, FLATTEN, STEP, closing, contiguous, slot
from .market import ROOT, STATE, cents, publish, universe
from .shadow import VERSION, latest, record, window
from .walk_forward import MIN_BASKET


class FeedError(Exception):
    """Only fixed operator-safe diagnostics are exposed by the CLI."""


def pins(meta, names):
    selected = {}
    for s in names:
        row = meta.get(s, {})
        n = row.get("con_id")
        if (
            row.get("symbol") != s
            or row.get("source") != "IBKR ContractDetails"
            or type(n) is not int
            or n <= 0
            or n in selected.values()
        ):
            raise FeedError("Missing or ambiguous contract pin")
        selected[s] = n
    if len(selected) < MIN_BASKET:
        raise FeedError("Insufficient configured symbols")
    return selected


def boundary(now):
    at = slot(now)
    end = closing(at.date())
    if (
        end
        and end.replace(hour=10, minute=5) <= at <= end - FLATTEN + STEP
        and 5 <= (now - at).total_seconds() < 75
    ):
        return at
    return None


def verify(ib, clock):
    managed = ib.managedAccounts()
    if len(managed) != 1 or not re.fullmatch(r"DU[0-9]+", managed[0]):
        raise FeedError("Unverified Paper session")
    accounts = {v.account for v in ib.accountSummary() if v.account not in ("All", "BASE")}
    if not ib.isConnected() or accounts != set(managed):
        raise FeedError("Missing or conflicting Paper summary")
    stamp = ib.reqCurrentTime()
    if stamp.utcoffset() is None or abs((stamp - clock()).total_seconds()) > 5:
        raise FeedError("TWS clock disagreement")


def history(ib, symbol, con_id, at, timeout):
    data = ib.reqHistoricalData(
        Stock(symbol, "SMART", "USD", conId=con_id),
        endDateTime=at,
        durationStr="1 D",
        barSizeSetting="5 mins",
        whatToShow="TRADES",
        useRTH=True,
        formatDate=2,
        keepUpToDate=False,
        timeout=timeout,
    )
    start = at.replace(hour=9, minute=30)
    return [
        Bar(
            b.date.astimezone(ET),
            cents(b.open),
            cents(b.high),
            cents(b.low),
            cents(b.close),
            int(b.volume),
        )
        for b in data
        if b.date.utcoffset() is not None and start <= b.date <= at - STEP
    ]


def capture(ib, at, contracts, clock, *, probe=False, port=7497):
    started = clock()
    if port not in (7497, 4002) or at > started:
        raise FeedError("Local Paper socket and closed bars required")
    deadline = (started if probe else at) + timedelta(seconds=75)
    bars, rejected, arrivals = {}, {}, {}
    ib.RequestTimeout = 7
    ib.RaiseRequestErrors = True
    try:
        ib.connect("127.0.0.1", port, clientId=121, readonly=True, timeout=5)
        verify(ib, clock)
        for symbol, con_id in sorted(contracts.items()):
            remaining = (deadline - clock()).total_seconds()
            if remaining < 1:
                rejected[symbol] = "deadline"
                continue
            if not ib.isConnected():
                raise FeedError("Disconnected")
            try:
                rows = history(ib, symbol, con_id, at, min(5, remaining))
                received = clock()
                if received >= deadline:
                    rejected[symbol] = "deadline"
                elif not contiguous(rows, at):
                    rejected[symbol] = "invalid history"
                else:
                    bars[symbol] = rows
                    arrivals[symbol] = received.isoformat()
            except Exception as exc:
                if getattr(exc, "code", None) in (100, 162, 420):
                    raise FeedError("Historical service unavailable or pacing restriction") from None
                rejected[symbol] = "request failed"
            ib.sleep(0.75)
        verify(ib, clock)
    finally:
        ib.disconnect()
    return bars, dict(
        start=started.isoformat(),
        boundary=at.isoformat(),
        arrivals=arrivals,
        elapsed=round((clock() - started).total_seconds(), 3),
        rejected=rejected,
    )


def signature(contracts):
    material = (
        VERSION + Path(__file__).read_text(encoding="utf-8") + json.dumps(contracts, sort_keys=True)
    )
    return sha256(material.encode("utf-8")).hexdigest()


def collect(ib, at, contracts, clock, directory, *, port=7497):
    if boundary(clock()) != at:
        raise FeedError("Not a current observation slot")
    version = signature(contracts)
    db = directory / "direct-v1.sqlite3"
    prior, totals = latest(db, version=version)
    if prior and prior["slot"] == at.isoformat():
        return dict(day=prior, summary=totals, ready=prior["symbols"], status="Already recorded")
    if prior and prior["slot"] > at.isoformat():
        raise FeedError("Clock moved backwards")
    bars, stats = capture(ib, at, contracts, clock, port=port)
    delay = (at + timedelta(seconds=60) - clock()).total_seconds()
    if delay > 0:
        ib.sleep(delay)
    now = clock()
    if slot(now) != at or not window(now):
        raise FeedError("Missed decision deadline")
    day = record(db, bars, now, sorted(contracts), version=version)
    _, totals = latest(db, version=version)
    result = dict(
        day=day,
        summary=totals,
        ready=len(bars),
        status=day["incomplete"] or day["action"],
        version=version,
        at=now.isoformat(),
        mode="Paper data only",
        collection=stats,
    )
    publish(directory / "direct-slots" / f"{at:%Y%m%d-%H%M}.json", result)
    publish(directory / "direct.json", result)
    return result


def clock():
    return datetime.now(ET)


def probe(ib, contracts, port):
    now = clock()
    at = closing(now.date())
    if not at or now < at:
        raise FeedError("Probe only after a scheduled close, on the same date")
    bars, stats = capture(ib, at, contracts, clock, probe=True, port=port)
    report = dict(
        mode="After-close diagnostic only",
        status="Probe complete" if len(bars) >= MIN_BASKET else "Insufficient complete histories",
        at=clock().isoformat(),
        ready=len(bars),
        requested=len(contracts),
        collection=stats,
    )
    publish(STATE / "direct-probe.json", report)
    print(
        json.dumps(
            {k: report[k] for k in ("mode", "ready", "requested")}
            | dict(elapsed=stats["elapsed"], rejected=stats["rejected"])
        ),
        flush=True,
    )
    if len(bars) < MIN_BASKET:
        raise SystemExit(1)


def watch(contracts, port):
    last = None
    while True:
        now = clock()
        at = boundary(now)
        if at and at != last:
            last = at
            result = collect(IB(), at, contracts, clock, STATE, port=port)
            print(at.isoformat(), result["status"], result["ready"], flush=True)
        time.sleep(3)


def blocked(directory, mode, error):
    reason = str(error) if isinstance(error, FeedError) else type(error).__name__
    name = "direct-probe.json" if mode == "probe" else "direct.json"
    status = f"Blocked: {reason}"
    publish(directory / name, dict(at=clock().isoformat(), status=status, mode=mode))
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("probe", "watch"))
    parser.add_argument("--port", type=int, choices=(7497, 4002), default=7497)
    args = parser.parse_args()
    # ib_insync can include account values in log messages. Keep this CLI aggregate-only.
    logging.disable(logging.CRITICAL)
    try:
        meta = json.loads(
            (ROOT / "runtime" / "stock_sector_classifications.json").read_text(encoding="utf-8")
        )
        contracts = pins(meta["symbols"], universe())
        STATE.mkdir(parents=True, exist_ok=True)
        with close_db(sqlite3.connect(STATE / "direct.lock", timeout=0)) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            try:
                if args.mode == "probe":
                    probe(IB(), contracts, args.port)
                else:
                    watch(contracts, args.port)
            except Exception as exc:
                parser.exit(1, blocked(STATE, args.mode, exc) + "\n")
    except FeedError as exc:
        parser.exit(1, f"Blocked: {exc}\n")
    except Exception as exc:
        parser.exit(1, f"Blocked: {type(exc).__name__}\n")


if __name__ == "__main__":
    main()
