"""IBKR Paper only. No mutation is exposed by the monitor or replay."""

from dataclasses import replace
from datetime import datetime
from decimal import Decimal
import json
import math
import os
import re
import time

from src.brokers.ibkr import IBKRClient
from ib_insync import MarketOrder
from src.config import SETTINGS
from .engine import Bar, ET, FEES, FLATTEN, STEP, closing, contiguous, slot
from .ledger import Blocked, require
from .market import ROOT, STATE, cents, universe


def identity(data, allowed):
    require(
        re.fullmatch(r"DU[0-9]+", allowed)
        and data.get("account_id") == allowed
        and data.get("environment") == "paper"
        and data.get("paper_verified") is True
        and data.get("managed_accounts") == data.get("summary_accounts") == [allowed],
        "Unverified or conflicting Paper account",
    )


def quote_ok(now, stamp, bid, ask, entry, stop):
    return (
        0 <= (now - stamp).total_seconds() <= 3
        and 0 < stop / 100 < bid <= ask
        and (ask - bid) / ask <= 0.001
        and abs(ask - entry / 100) <= 0.001 * ask
    )


def bracket(ib, plan, account):
    return ib.bracketOrder(
        "BUY",
        plan.qty,
        plan.entry / 100,
        plan.target / 100,
        plan.stop / 100,
        account=account,
        tif="DAY",
        outsideRth=False,
    )


def connect(book, session, *, factory=None, client_id_env="PAPER_DESK_CLIENT_ID",
            default_cid=120):
    """Connect a dedicated Paper client. `factory` builds the worker (default
    ORB Paper); LP/PRB passes its own class and a separate client-id namespace
    so the two workers can share one paper account without colliding."""
    account = os.getenv("PAPER_DESK_ACCOUNT", "")
    require(
        os.getenv("PAPER_DESK_ENABLE") == "YES"
        and SETTINGS.paper_trading
        and not SETTINGS.dry_run_mode
        and not SETTINGS.decision_agent.allow_live_trading
        and not SETTINGS.inefficiency_reclaim.allow_live_trading
        and os.getenv("ALLOW_LIVE_TRADING", "false").lower() in ("false", "0", "no")
        and re.fullmatch(r"DU[0-9]+", account),
        "Paper execution permissions missing or unsafe",
    )
    clock = lambda: datetime.now(ET)
    require(session == str(clock().date()) and closing(clock().date()), "Session not authorized")
    client = IBKRClient()
    cid = int(os.getenv(client_id_env, str(default_cid)))
    require(
        client.config.host in {"localhost", "127.0.0.1"}
        and client.config.port in (7497, 4002)
        and cid >= 120
        and cid != client.config.client_id,
        "Use a dedicated local paper socket and client",
    )
    client.config = replace(client.config, client_id=cid, reconnect_retries=1)
    client.ib.RequestTimeout = 8
    client.ib.RaiseRequestErrors = True
    try:
        client.connect()
        paper = (factory or Paper)(client, account, cid, book, clock)
        paper.check()
        return paper
    except Exception:
        client.disconnect()
        raise


class Paper:
    def __init__(self, client, account, client_id, book, clock):
        self.client, self.ib = client, client.ib
        self.account, self.cid = account, client_id
        self.book, self.clock = book, clock
        self.session = clock().date()

    def check(self):
        require(self.ib.isConnected() and self.clock().date() == self.session, "Disconnected or expired")
        identity(self.client.get_account_identity(), self.account)
        require(abs((self.ib.reqCurrentTime() - self.clock()).total_seconds()) <= 5, "Clock discrepancy")

    def halted(self):
        return (STATE / "HALT").exists()

    def contract(self, symbol, expected=None):
        if expected is None:
            cache = json.loads(
                (ROOT / "runtime" / "stock_sector_classifications.json").read_text(encoding="utf-8")
            )
            row = cache["symbols"][symbol]
            require(
                row["symbol"] == symbol and row["source"] == "IBKR ContractDetails", "Unpinned contract"
            )
            expected = row["con_id"]
        c = self.client.create_stock_contract(symbol)
        require(
            c.conId == expected
            and expected > 0
            and c.symbol == symbol
            and c.secType == "STK"
            and c.currency == "USD"
            and c.exchange == "SMART",
            "Contract mismatch",
        )
        return c

    def load(self, at):
        self.flat()
        bars, skipped = {}, []
        for symbol in universe():
            if self.halted() or (self.clock() - at).total_seconds() >= 75:
                skipped.append(symbol)
                continue
            try:
                c = self.contract(symbol)
                data = self.ib.reqHistoricalData(
                    c,
                    endDateTime=at,
                    durationStr="1 D",
                    barSizeSetting="5 mins",
                    whatToShow="TRADES",
                    useRTH=True,
                    formatDate=2,
                    timeout=5,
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
                    if b.date.utcoffset() is not None
                    and at.replace(hour=9, minute=30) <= b.date <= at - STEP
                ]
                if contiguous(rows, at):
                    bars[symbol] = rows
                else:
                    skipped.append(symbol)
            except (KeyError, ValueError, ArithmeticError, Blocked):
                skipped.append(symbol)
            self.ib.sleep(0.75)
        return bars, skipped

    def quote(self, contract):
        # Tick-by-tick only. ib_insync timestamps reception, not exchange generation.
        ticker = self.ib.reqTickByTickData(contract, "BidAsk")
        updates = []

        def collect(update):
            updates.extend(update.tickByTicks)

        ticker.updateEvent += collect
        deadline = time.monotonic() + 4
        try:
            while time.monotonic() < deadline:
                self.ib.sleep(0.05)
                if updates:
                    tick = updates[-1]
                    require(
                        tick.bidSize > 0 and tick.askSize > 0 and ticker.marketDataType == 1,
                        "Missing real-time two-sided market",
                    )
                    return tick.time, tick.bidPrice, tick.askPrice
            raise Blocked("No current BidAsk subscription")
        finally:
            ticker.updateEvent -= collect
            self.ib.cancelTickByTickData(contract, "BidAsk")

    def flat(self):
        self.check()
        require(not self.book.active(), "Reservation pending")
        # Shared paper account: foreign orders/positions are not mine to manage.
        # The PD orderRef namespace is the worker's; any open order carrying it
        # (even under a different clientId) means unresolved state and must block.
        mine = [t for t in self.ib.reqAllOpenOrders() if t.order.orderRef.startswith("PD")]
        require(not mine, "Paper Desk working orders remain: inspect TWS")
        today = {r["con_id"] for r in self.book.day(self.clock())["rows"]}
        if today:
            leftover = [p for p in self.ib.reqPositions()
                        if p.position and p.contract.conId in today]
            require(not leftover, "Unsettled position from today's trades")
        self.session_executions()

    def session_executions(self, active=None):
        known = {r["ref"]: r for r in self.book.day(self.clock())["rows"] if r["state"] == "CLOSED"}
        if active is not None:
            known[active["ref"]] = active
        executions = []
        seen = set()
        for fill in self.ib.reqExecutions():
            e = fill.execution
            if e.clientId != self.cid:
                continue  # Shared account: another client's fills are not mine.
            if e.time.astimezone(ET).date() != self.session:
                require(active is None or e.orderRef != active["ref"], "Execution conflict")
                continue
            row = known.get(e.orderRef)
            require(
                row is not None
                and e.acctNumber == self.account
                and fill.contract.conId == row["con_id"]
                and (
                    e.orderId in row["ids"]
                    or (row["exit_id"] is not None and e.orderId == row["exit_id"])
                )
                and e.side == ("BOT" if e.orderId == row["ids"][0] else "SLD"),
                "Unowned executions: inspect TWS",
            )
            # IBKR corrections share the execution ID prefix and change the numeric suffix.
            # Do not count both versions or assume which one a stale callback represents.
            prefix, dot, suffix = e.execId.rpartition(".")
            key = prefix if dot and suffix.isdecimal() else e.execId
            require(key and key not in seen, "Duplicate or corrected execution: inspect TWS")
            seen.add(key)
            executions.append(fill)
        return executions

    def submit(self, plan, at):
        require(not self.halted(), "Halted")
        self.flat()
        contract = self.contract(plan.symbol)
        # Shared-account safety: never trade into a pre-existing position on the
        # same contract; attribution would be ambiguous and the exit uncertain.
        require(
            not any(p.position and p.contract.conId == contract.conId
                    for p in self.ib.reqPositions()),
            "Pre-existing position on traded contract",
        )
        funds = [
            float(v.value)
            for v in self.ib.accountSummary()
            if v.account == self.account and v.tag == "AvailableFunds" and v.currency == "USD"
        ]
        require(
            len(funds) == 1
            and math.isfinite(funds[0])
            and cents(funds[0]) >= plan.entry * plan.qty + FEES,
            "Insufficient or unverified USD funds",
        )
        stamp, bid, ask = self.quote(contract)
        self.flat()
        legs = bracket(self.ib, plan, self.account)
        now = self.clock()
        require(
            slot(now) == at and quote_ok(now, stamp, bid, ask, plan.entry, plan.stop),
            "Stale or unsafe quote",
        )
        require(not self.halted(), "Halted")
        item = self.book.reserve(now, plan, contract.conId, [o.orderId for o in legs])
        for order in legs:
            order.orderRef = item["ref"]
            require(self.ib.isConnected() and not self.halted(), "Interrupted bracket: reconcile")
            self.ib.placeOrder(contract, order)
        self.book.change(item, "WORKING")

    def owned(self, trade, item):
        o = trade.order
        return (
            o.clientId == self.cid
            and o.account == self.account
            and o.orderRef == item["ref"]
            and trade.contract.conId == item["con_id"]
            and trade.contract.symbol == item["symbol"]
            and (
                o.orderId in item["ids"]
                or (item["exit_id"] is not None and o.orderId == item["exit_id"])
            )
        )

    def reconcile_legs(self, item, working, quantities):
        """A missing order or isDone() alone cannot prove that a leg was cancelled."""
        local = {}
        for trade in self.ib.trades():
            if not self.owned(trade, item):
                continue
            oid = trade.order.orderId
            require(oid not in local, "Conflicting local orders")
            local[oid] = trade
        for oid, confirmed in quantities.items():
            expected = item.get("exit_qty") if oid == item["exit_id"] else item["qty"]
            require(expected and confirmed <= expected, "Unexpected leg quantity")
            trade = local.get(oid)
            if oid in working:
                # Callbacks can advance local status during position/execution requests.
                for visible in (working[oid], trade):
                    if visible is not None:
                        require(
                            not visible.isDone() and 0 <= visible.orderStatus.filled <= confirmed,
                            "Order changed during reconciliation",
                        )
                continue
            if trade is None:
                # After reconnect a fully executed leg can predate the local trade cache.
                require(confirmed == expected, "Bracket state unknown: inspect TWS")
                continue
            status = trade.orderStatus
            require(
                status.filled == confirmed
                and (
                    status.status in ("Cancelled", "ApiCancelled")
                    or (status.status == "Filled" and confirmed == trade.order.totalQuantity > 0)
                ),
                "Terminal status and executions disagree: inspect TWS",
            )

    def snapshot(self, item):
        # Shared account: manage only orders carrying this reservation's
        # orderRef. Foreign orders (other refs) are ignored, never cancelled.
        # An order carrying my ref but failing ownership (clientId/account/ids)
        # is tampering or a crash leftover and must block, not be silently dropped.
        orders = [t for t in self.ib.reqAllOpenOrders() if t.order.orderRef == item["ref"]]
        require(all(self.owned(t, item) for t in orders), "Order ownership conflict: inspect TWS")
        working = {t.order.orderId: t for t in orders}
        require(len(working) == len(orders), "Duplicate broker order")
        quantities, bought, sold, net = self.execution_totals(item, self.session_executions(item))
        held = bought - sold
        # Position is tracked from my own fills only; a foreign position on the
        # same contract cannot be attributed, so held comes from executions.
        require(0 <= sold <= bought <= item["qty"], "Position and execution mismatch")
        # Cross-check against the broker's net position on this contract. A
        # foreign client trading the same contract would diverge and must block.
        broker_held = sum(p.position for p in self.ib.reqPositions()
                          if p.position and p.contract.conId == item["con_id"])
        require(held == broker_held, "Position and execution mismatch")
        self.reconcile_legs(item, working, quantities)
        return working, bought, held, net

    def execution_totals(self, item, executions):
        quantities = dict.fromkeys(item["ids"], 0)
        if item["exit_id"] is not None:
            require(item["exit_id"] not in quantities, "Duplicate exit ID")
            quantities[item["exit_id"]] = 0
        reports = {f.execution.execId: f.commissionReport for f in self.ib.fills()}
        bought = sold = 0
        amount = Decimal(0)
        fees_ready = True
        seen = set()
        for f in executions:
            e = f.execution
            if e.orderRef != item["ref"]:
                continue
            buy = e.orderId == item["ids"][0]
            require(
                e.acctNumber == self.account
                and e.clientId == self.cid
                and f.contract.conId == item["con_id"]
                and e.orderId in quantities
                and e.side == ("BOT" if buy else "SLD")
                and e.execId
                and e.execId not in seen
                and 0 < int(e.shares) == e.shares
                and 0 < e.price < 1e7
                and e.time.astimezone(ET).date() == self.session,
                "Execution conflict",
            )
            seen.add(e.execId)
            qty = int(e.shares)
            quantities[e.orderId] += qty
            bought += qty if buy else 0
            sold += 0 if buy else qty
            amount += Decimal(str(e.price)) * (-qty if buy else qty)
            fee = reports.get(e.execId)
            if (
                not fee
                or fee.execId != e.execId
                or fee.currency != "USD"
                or not abs(fee.commission) < 1e6
            ):
                fees_ready = False
            else:
                amount -= Decimal(str(fee.commission))
        return quantities, bought, sold, cents(amount) if fees_ready else None

    def reconcile_close(self):
        self.check()
        require(not self.book.active(), "Unresolved reservation: inspect TWS")

        def require_empty():
            # Shared account: my sleeve must be flat at close; foreign
            # positions/orders under other refs are not mine. Any open order in
            # the PD namespace, and any position on a contract I traded today,
            # means my sleeve is not flat.
            mine = [t for t in self.ib.reqAllOpenOrders() if t.order.orderRef.startswith("PD")]
            today = {r["con_id"] for r in self.book.day(self.clock())["rows"]}
            leftover = [p for p in self.ib.reqPositions()
                        if p.position and p.contract.conId in today] if today else []
            require(not mine and not leftover,
                    "Close positions or working orders remain: inspect TWS")

        executions = self.session_executions()
        require_empty()
        confirmed = self.session_executions()
        require({f.execution.execId: f.execution for f in executions}
                == {f.execution.execId: f.execution for f in confirmed},
                "Close executions changed during reconciliation")
        require_empty()
        rows = [r for r in self.book.day(self.clock())["rows"] if r["state"] == "CLOSED"]
        for row in rows:
            _, bought, sold, net = self.execution_totals(row, confirmed)
            require(
                0 < bought == sold == row.get("filled") <= row["qty"]
                and type(net) is int and net == row["pnl"],
                "Close fills or commissions disagree with ledger",
            )
        self.check()
        return sum(row["pnl"] for row in rows), len(rows)

    @staticmethod
    def protected(item, orders):
        parent, target, stop = item["ids"]
        for oid, kind, price in [(target, "LMT", item["target"]), (stop, "STP", item["stop"])]:
            if oid not in orders:
                return False
            t = orders[oid]
            o = t.order
            if not (
                o.action == "SELL"
                and o.parentId == parent
                and o.orderType == kind
                and o.tif == "DAY"
                and not o.outsideRth
                and not t.orderStatus.filled
                and o.totalQuantity == t.orderStatus.remaining == item["qty"]
                and t.orderStatus.status in ("PreSubmitted", "Submitted")
                and cents(o.lmtPrice if kind == "LMT" else o.auxPrice) == price
            ):
                return False
        return True

    def manage(self):
        self.check()
        item = self.book.active()
        now = self.clock()
        at = datetime.fromisoformat(item["stamp"])
        end = closing(now.date())
        require(now.date() == at.date() and end and now < end, "Unresolved outside session: inspect TWS")
        orders, bought, held, net = self.snapshot(item)
        if not held and bought and not orders:
            require(net is not None, "Awaiting commissions")
            self.book.finish(item, net, filled=bought, closed=now.isoformat())
            return "Closed"
        if item["exit_id"]:
            require(set(orders) == {item["exit_id"]}, "Exit unconfirmed: inspect TWS")
            exit_trade = orders[item["exit_id"]]
            order, status = exit_trade.order, exit_trade.orderStatus
            require(
                order.action == "SELL"
                and order.orderType == "MKT"
                and order.tif == "DAY"
                and not order.outsideRth
                and not order.parentId
                and status.status in ("PendingSubmit", "PreSubmitted", "Submitted")
                and status.remaining == held > 0
                and order.totalQuantity == item["exit_qty"] == status.filled + held,
                "Exit details conflict: inspect TWS",
            )
            return "Exit pending"
        parent = item["ids"][0]
        protected = self.protected(item, orders)
        if item["state"] != "DRAIN" and not self.halted() and now < end - FLATTEN:
            if held == item["qty"] and protected and parent not in orders:
                return "Protected"
            if not bought and parent in orders and now < at + STEP and protected:
                o = orders[parent].order
                if (
                    o.action == "BUY"
                    and o.orderType == "LMT"
                    and o.totalQuantity == item["qty"]
                    and cents(o.lmtPrice) == item["entry"]
                ):
                    return "Entry pending"
        # Keep protection until the parent is terminal. Never stack a market exit on working sells.
        if orders:
            if held and parent not in orders:
                # Before removing the stop, prove we can construct a close for this exact contract.
                self.contract(item["symbol"], item["con_id"])
                self.check()
            if item["state"] != "DRAIN":
                self.book.change(item, "DRAIN")
            for oid in ([parent] if parent in orders else list(orders)):
                if orders[oid].orderStatus.status != "PendingCancel":
                    self.ib.cancelOrder(orders[oid].order)
            return "Cancelling"
        if not held:
            self.book.change(item, "VOID")
            return "Unfilled"
        contract = self.contract(item["symbol"], item["con_id"])
        self.check()
        current, _, quantity, _ = self.snapshot(item)
        require(not current and quantity == held and self.clock() < end, "Exit state changed")
        exit_order = MarketOrder(
            "SELL",
            held,
            account=self.account,
            orderRef=item["ref"],
            orderId=self.ib.client.getReqId(),
            tif="DAY",
            outsideRth=False,
        )
        require(exit_order.orderId > 0 and exit_order.orderId not in item["ids"], "Invalid exit ID")
        self.book.change(item, "EXITING", exit_id=exit_order.orderId, exit_qty=held)
        self.ib.placeOrder(contract, exit_order)
        return "Exit pending"
