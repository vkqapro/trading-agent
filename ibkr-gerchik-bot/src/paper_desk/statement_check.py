"""Dry-run reconciliation of a local IBKR Activity Flex XML export. No broker or config imports."""
import argparse
from collections import defaultdict
from contextlib import closing as close_db
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
from xml.etree import ElementTree as XML

from .engine import ET, closing
from .market import STATE, cents, publish
from .session_evidence import validate

MAX_XML_BYTES = 8 * 1024 * 1024


class StatementError(ValueError):
    """A fixed operator-safe error; never includes raw broker data."""


def require(condition, reason):
    if not condition:
        raise StatementError(reason)


def trade_date(value, day):
    return value in (day.isoformat(), day.strftime("%Y%m%d"))


def number(attrib, key):
    value = attrib.get(key, "")
    require(re.fullmatch(r"-?\d{1,12}(?:\.\d{1,8})?", value), "Missing or unsupported numeric field")
    return Decimal(value)


def parse_activity(raw, account, day):
    require(re.fullmatch(r"DU[0-9]+", account or ""), "Set the expected Paper account privately")
    require(closing(day) and 0 < len(raw) <= MAX_XML_BYTES, "Invalid session or XML size")
    message = raw.decode("utf-8-sig")
    require(not re.search(r"<!\s*(DOCTYPE|ENTITY)\b", message, re.I), "XML declarations with entities are not allowed")
    doc = XML.fromstring(message)
    container = doc.find("FlexStatements")
    statements = [] if container is None else list(container)
    require(doc.tag == "FlexQueryResponse" and doc.get("type") == "AF" and len(statements) == 1,
            "Expected one Activity Flex statement")
    statement, = statements
    require(statement.tag == "FlexStatement" and statement.get("accountId") == account
            and trade_date(statement.get("fromDate"), day) and trade_date(statement.get("toDate"), day),
            "Statement account or single-day scope disagrees")
    sections = statement.findall("Trades")
    require(len(sections) == 1, "Trades section missing or ambiguous")
    require(sum(1 for _ in doc.iter("Trade")) == len(sections[0]), "Unexpected trades outside the execution section")
    seen = set()
    grouped = defaultdict(list)
    for node in sections[0]:
        a = node.attrib
        require(node.tag == "Trade" and a.get("levelOfDetail", "").upper() == "EXECUTION"
                and a.get("accountId") == account and trade_date(a.get("tradeDate"), day)
                and a.get("assetCategory") == "STK" and a.get("currency") == a.get("ibCommissionCurrency") == "USD",
                "Unexpected account, asset, currency, or non-execution row")
        execution = a.get("ibExecID", "")
        base, sep, suffix = execution.rpartition(".")
        key = base if sep and suffix.isdecimal() else execution
        require(key and key not in seen, "Duplicate, corrected, or missing execution ID")
        seen.add(key)
        ref = a.get("orderReference", "")
        require(ref and a.get("symbol"), "Execution missing order reference or symbol")
        qty, price, commission, taxes = (number(a, k) for k in ("quantity", "tradePrice", "ibCommission", "taxes"))
        side = a.get("buySell")
        require((side == "BUY" and qty > 0 or side == "SELL" and qty < 0)
                and qty == int(qty) and price > 0 and taxes == 0,
                "Unsupported side, fractional shares, or separate trade taxes")
        cash = -qty * price + commission
        require(cents(cash) == cents(number(a, "netCash")), "Execution cash disagrees with reported net cash")
        grouped[ref].append((a["symbol"], number(a, "conid"), int(qty), cash))
    return grouped


def bounded_read(path):
    with path.open("rb") as handle:
        raw = handle.read(MAX_XML_BYTES + 1)
    require(len(raw) <= MAX_XML_BYTES, "Statement exceeds size limit")
    return raw


def records(directory, day):
    path = directory / "orders.sqlite3"
    with close_db(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        rows = db.execute("SELECT ref, data, state, pnl FROM orders WHERE day=?", (day.isoformat(),)).fetchall()
    require(all(state in ("CLOSED", "VOID") for _, _, state, _ in rows), "Local session has unresolved reservations")
    return {ref: dict(json.loads(data), pnl=pnl) for ref, data, state, pnl in rows if state == "CLOSED"}


def reconcile(directory, raw, account, day, now):
    fills = parse_activity(raw, account, day)
    stamp = day.isoformat()
    path = directory / "close-evidence" / f"{stamp}.json"
    observed = validate(json.loads(path.read_text(encoding="utf-8")))
    require(observed["date"] == stamp and datetime.fromisoformat(observed["verified_at"]) <= now,
            "No matching historical broker close evidence")
    expected = records(directory, day)
    require(bool(expected), "No filled trades to corroborate; empty exports do not prove account coverage")
    require(expected.keys() == fills.keys(), "Unexpected or missing order references in statement")
    running_net = execution_rows = 0
    for ref, local in expected.items():
        lst = fills[ref]
        require(all(symbol == local["symbol"] and con == local["con_id"] for symbol, con, _, _ in lst),
                "Statement contract disagrees with ledger")
        bought = sum(q for _, _, q, _ in lst if q > 0)
        sold = -sum(q for _, _, q, _ in lst if q < 0)
        net = cents(sum((v for _, _, _, v in lst), Decimal(0)))
        require(0 < bought == sold == local["filled"] <= local["qty"] and net == local["pnl"],
                "Statement quantity or commission-inclusive net disagrees")
        running_net += net
        execution_rows += len(lst)
    require(running_net == observed["net"] and len(expected) == observed["trades"],
            "Statement disagrees with close evidence")
    return dict(source="paper-local-flex-corroboration-v1", status="matched", date=stamp,
                net=running_net, trades=len(expected), execution_rows=execution_rows,
                decision_coverage_complete=observed["coverage_complete"], statement_sha256=sha256(raw).hexdigest(),
                account_coverage_verified=False, execution_ready=False)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("statement", type=Path)
    cli.add_argument("--session", type=date.fromisoformat, required=True)
    cli.add_argument("--out", type=Path, help="Optional new file for the redacted corroboration report")
    args = cli.parse_args()
    if args.out and args.out.exists():
        cli.error("Output file must be new")
    try:
        result = reconcile(STATE, bounded_read(args.statement), os.getenv("PAPER_DESK_ACCOUNT"),
                           args.session, datetime.now(ET))
    except StatementError as exc:
        cli.exit(2, f"Unverified: {exc}.\n")
    except (OSError, ValueError, TypeError, KeyError, XML.ParseError, sqlite3.Error, InvalidOperation):
        cli.exit(2, "Unverified: statement, ledger, or close evidence could not be read or validated.\n")
    if args.out:
        publish(args.out, result)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
