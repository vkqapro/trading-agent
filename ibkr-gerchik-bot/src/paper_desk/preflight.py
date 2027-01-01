"""Read-only Paper Desk operator preflight. Does not import the execution worker."""
import argparse
from contextlib import closing as close_db
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
import logging
import os
import re
import sqlite3

from ib_insync import IB

from .engine import CAPITAL, ET, SLEEVE_DOLLARS, closing
from .feed import FeedError, verify
from .market import STATE, publish

PORTS = (7497, 4002)
CLIENT_ID = 123


def local_health(directory):
    ledger = directory / "orders.sqlite3"
    result: dict[str, str | int | bool | None] = dict(
        halt=(directory / "HALT").exists(), ledger="missing", reservations=None)
    if ledger.exists():
        try:
            with close_db(sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                result["reservations"] = db.execute(
                    "SELECT COUNT(*) FROM orders WHERE state IS NULL OR state NOT IN ('CLOSED','VOID')"
                ).fetchone()[0]
            result["ledger"] = "readable"
        except (OSError, sqlite3.Error):
            result["ledger"] = "unreadable"
    return result


def broker_health(ib, port, clock, expected=None, *, capital=CAPITAL):
    if port not in PORTS:
        raise ValueError("Use a local Paper TWS or Gateway port")
    result: dict[str, str | int | None] = dict(
        status="unavailable", identity="unverified", account_pin="not checked", funds="unverified",
        exposure="unverified", positions=None, working_orders=None, failure=None)
    phase = "local connection"
    ib.RequestTimeout = 7
    ib.RaiseRequestErrors = True
    try:
        ib.connect("127.0.0.1", port, clientId=CLIENT_ID, readonly=True, timeout=4)
        phase = "identity or clock"
        verify(ib, clock)
        account, = ib.managedAccounts()
        result["identity"] = "verified Paper"
        if not expected:
            result["account_pin"] = "not configured"
        elif not re.fullmatch(r"DU[0-9]+", expected) or account != expected:
            result["account_pin"] = "mismatch"
            result["failure"] = "dedicated account pin"
            return result
        else:
            result["account_pin"] = "matched"
        phase = "USD available funds"
        values = [v.value for v in ib.accountSummary()
                  if v.account == account and v.currency == "USD" and v.tag == "AvailableFunds"]
        if len(values) == 1:
            try:
                dollars = Decimal(values[0])
                if dollars.is_finite():
                    result["funds"] = "sleeve funded" if dollars >= Decimal(capital) / 100 else "below sleeve"
            except (InvalidOperation, TypeError, ValueError):
                pass
        phase = "orders or positions"
        orders = len(ib.reqAllOpenOrders())
        positions = sum(bool(p.position) for p in ib.reqPositions())
        phase = "identity or clock recheck"
        # A second current-time request in the same burst timed out on Paper TWS.
        # Pace the request rather than relaxing the clock-skew tolerance.
        ib.sleep(2)
        verify(ib, clock)
        if ib.managedAccounts() != [account]:
            raise FeedError("Account changed")
        result.update(status="observed", positions=positions, working_orders=orders,
                      exposure="flat snapshot" if not (orders or positions) else "open exposure")
    except Exception:
        # Do not emit broker errors or account identifiers; report only the failed read phase.
        result["failure"] = phase
    finally:
        ib.disconnect()
    return result


def preflight(ib, port, clock, directory, expected=None, *, capital=CAPITAL):
    now = clock()
    end = closing(now.date())
    next_session = next((day.isoformat() for offset in range(1, 11)
                         if closing(day := now.date() + timedelta(days=offset))), None)
    local = local_health(directory)
    broker = broker_health(ib, port, clock, expected, capital=capital)
    return dict(source="paper-preflight-v1", at=now.isoformat(), port=port, read_only=True, capital=capital,
                calendar="session scheduled" if end else "no session on desk calendar",
                next_session=next_session, broker=broker, local=local, execution_ready=False,
                not_tested=["live bid/ask", "market data pacing", "order acceptance", "strategy profitability"])


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, choices=PORTS, default=7497)
    cli.add_argument("--capital", type=int, choices=SLEEVE_DOLLARS, default=10_000, help="Proposed sleeve in USD")
    cli.add_argument("--save", action="store_true", help="Publish redacted local preflight for the monitor")
    args = cli.parse_args()
    logging.disable(logging.CRITICAL)
    result = preflight(IB(), args.port, lambda: datetime.now(ET), STATE, os.getenv("PAPER_DESK_ACCOUNT"),
                       capital=args.capital * 100)
    if args.save:
        publish(STATE / "preflight.json", result)
    print(json.dumps(result))
    return 0 if result["broker"]["status"] == "observed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
