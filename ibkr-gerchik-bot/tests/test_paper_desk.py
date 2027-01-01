from datetime import date, datetime, timedelta

import pytest


def test_budget_counts_open_and_realized_losses_without_recycling_wins():
    from src.paper_desk.engine import budget, size

    assert budget([-25000, 40000, -20000], 4000) == 1000
    assert budget([-50000], 0) == 0
    plan = size("AMD", 10000, 9949, 1000)
    assert plan.risk <= 1000
    assert (plan.target - plan.entry) * 2 >= 5 * (plan.entry - plan.stop)
    assert size("AMD", 10000, 9970, 50000).qty * 10000 <= 1_000_000
    assert size("AMD", 10000, 10000, 50000) is None


def sample():
    from src.paper_desk.engine import ET, Bar

    start = datetime(2026, 12, 24, 9, 30, tzinfo=ET)
    rows = [Bar(start + timedelta(minutes=i * 5), 10000, 10040, 9980, 10020, 100000) for i in range(6)]
    rows.append(Bar(start + timedelta(minutes=30), 10020, 10080, 10010, 10075, 200000))
    return rows


def test_scan_requires_closed_contiguous_bars_and_known_session():
    from src.paper_desk.engine import scan, closing

    rows = sample()
    now = rows[-1].at + timedelta(minutes=5)
    assert closing(now.date()).hour == 13
    assert closing(date(2027, 1, 1)) is None
    assert closing(date(2030, 2, 1)) is None
    assert scan({"AMD": rows}, now, [], set())[0].symbol == "AMD"
    for bad in [rows[:-1], rows[1:], rows + [rows[-1]]]:
        assert not scan({"AMD": bad}, now, [], set())
    assert not scan({"AMD": rows}, now - timedelta(seconds=1), [], set())
    assert not scan({"AMD": rows}, now, [], {"AMD"})
    assert not scan({"AMD": rows}, now, [-50000], set())


def test_replay_stop_first_flatten_and_unresolved():
    from src.paper_desk.engine import Bar, STEP
    from src.paper_desk.replay import replay_day, summary

    rows = sample()
    at = rows[-1].at + STEP
    both = Bar(at, 10075, 10500, 9900, 10300, 100000)
    day = replay_day({"AMD": rows + [both]}, at.date())
    assert day["trades"][0]["reason"] == "STOP"
    assert day["net"] < 0 and day["passed"] is False
    rest = [Bar(at + i * STEP, 10075, 10100, 10060, 10080, 100000) for i in range(33)]
    assert replay_day({"AMD": rows + rest}, at.date())["trades"][0]["reason"] == "TIME"
    broken = replay_day({"AMD": rows + rest[:1]}, at.date())
    assert broken["net"] is None and broken["passed"] is None
    assert summary([day, broken])["incomplete"] == 1


def test_reservations_survive_restart_and_exclude_another_position(tmp_path):
    from src.paper_desk.engine import size, STEP
    from src.paper_desk.ledger import Book, Blocked

    now = sample()[-1].at + STEP
    path = tmp_path / "paper.db"
    plan = size("AMD", 10076, 9979, 50000)
    book = Book(path)
    item = book.reserve(now, plan, 4391, [5, 6, 7])
    again = Book(path)
    assert again.active() == item
    assert again.day(now)["remaining"] == 50000 - plan.risk
    with pytest.raises(Blocked):
        again.reserve(now + STEP, size("AAPL", 10000, 9900, 50000), 265598, [8, 9, 10])
    with pytest.raises(Blocked):
        again.reserve(now + timedelta(days=4), plan, 4391, [8, 9, 10])
    book.finish(item, -50000)
    assert again.day(now)["remaining"] == 0
    with pytest.raises(Blocked):
        again.reserve(now + STEP, size("AAPL", 10000, 9900, 50000), 265598, [8, 9, 10])


def test_reject_invalid_and_over_budget_brackets(tmp_path):
    from src.paper_desk.engine import Plan, STEP
    from src.paper_desk.ledger import Book, Blocked

    book = Book(tmp_path / "paper.db")
    for qty, target in [(50, 10249), (101, 10300), (0, 10300), (100, 10300)]:
        with pytest.raises(Blocked):
            book.reserve(sample()[-1].at + STEP, Plan("AMD", 10000, 9900, target, qty), 4391, [5, 6, 7])


def test_account_and_market_data_firewall():
    from src.paper_desk.broker import identity, quote_ok
    from src.paper_desk.ledger import Blocked

    now = sample()[-1].at
    evidence = dict(
        account_id="DU123",
        summary_accounts=["DU123"],
        managed_accounts=["DU123"],
        environment="paper",
        paper_verified=True,
    )
    identity(evidence, "DU123")
    for change in [
        dict(environment="live"),
        dict(managed_accounts=["DU123", "U1"]),
        dict(summary_accounts=[]),
        dict(account_id="DU1"),
        dict(paper_verified=False),
    ]:
        with pytest.raises(Blocked):
            identity({**evidence, **change}, "DU123")
    assert quote_ok(now, now, 100, 100.01, 10002, 9900)
    assert not quote_ok(now, now - timedelta(seconds=6), 100, 100.01, 10002, 9900)
    assert not quote_ok(now, now, 99, 100.01, 10002, 9900)
    assert not quote_ok(now, now, 101, 101.02, 10002, 9900)


def test_native_bracket_links_transmit_and_account():
    from src.paper_desk.broker import bracket
    from src.paper_desk.engine import size
    from ib_insync import IB

    ib = IB()
    ib.client.getReqId = iter([31, 32, 33]).__next__
    legs = bracket(ib, size("AMD", 10000, 9900, 50000), "DU123")
    assert [o.transmit for o in legs] == [False, False, True]
    assert [o.parentId for o in legs] == [0, 31, 31]
    assert [o.orderType for o in legs] == ["LMT", "LMT", "STP"]
    assert all(o.account == "DU123" and o.tif == "DAY" and not o.outsideRth for o in legs)


class Sim:
    """No sockets. Drive actual ib_insync orders through a controllable broker boundary."""

    def __init__(self):
        from ib_insync import IB, Stock

        self.ib = IB()
        self.ib.client.getReqId = iter(range(11, 21)).__next__
        self.contract = Stock("AMD", "SMART", "USD", conId=4391)
        self.now = sample()[-1].at + timedelta(minutes=5)
        self.orders, self.fills, self.pos = [], [], []
        self.ib.reqAllOpenOrders = lambda: [t for t in self.orders if not t.isDone()]
        self.ib.reqPositions = lambda: self.pos
        self.ib.reqExecutions = self.ib.fills = lambda: self.fills
        self.ib.trades = lambda: self.orders
        self.ib.reqCurrentTime = lambda: self.now
        self.ib.isConnected = lambda: True
        self.ib.placeOrder = self.place
        self.ib.cancelOrder = self.cancel
        self.ib.accountSummary = lambda: [
            type(
                "Cash", (), dict(account="DU123", tag="AvailableFunds", value="10000", currency="USD")
            )()
        ]

    def place(self, contract, order):
        from ib_insync import Trade, OrderStatus

        order.clientId = 120
        self.orders.append(
            Trade(contract, order, OrderStatus(status="Submitted", remaining=order.totalQuantity))
        )
        return self.orders[-1]

    def cancel(self, order):
        for t in self.orders:
            if t.order == order:
                t.orderStatus.status = "Cancelled"

    def fill(self, i, qty, price):
        from ib_insync import Fill, CommissionReport, Execution, Position

        t = self.orders[i]
        o = t.order
        t.orderStatus.filled += qty
        t.orderStatus.remaining -= qty
        if not t.orderStatus.remaining:
            t.orderStatus.status = "Filled"
        e = Execution(
            execId=str(i),
            orderId=o.orderId,
            orderRef=o.orderRef,
            clientId=120,
            acctNumber="DU123",
            shares=qty,
            side="BOT" if i == 0 else "SLD",
            price=price,
            time=self.now,
        )
        self.fills.append(
            Fill(t.contract, e, CommissionReport(execId=str(i), commission=1, currency="USD"), self.now)
        )
        held = sum(f.execution.shares * (1 if f.execution.side == "BOT" else -1) for f in self.fills)
        self.pos = [Position("DU123", t.contract, held, 100)] if held else []


def submitted(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from src.paper_desk.broker import Paper
    from src.paper_desk.engine import scan
    from src.paper_desk.ledger import Book

    sim = Sim()
    client = SimpleNamespace(
        ib=sim.ib,
        get_account_identity=lambda: dict(
            environment="paper",
            managed_accounts=["DU123"],
            summary_accounts=["DU123"],
            account_id="DU123",
            paper_verified=True,
        ),
    )
    worker = Paper(client, "DU123", 120, Book(tmp_path / "state.db"), lambda: sim.now)
    monkeypatch.setattr(worker, "contract", lambda *args: sim.contract)
    monkeypatch.setattr(worker, "quote", lambda c: (sim.now, 100.74, 100.75))
    monkeypatch.setattr(worker, "halted", lambda: False)
    plan = scan({"AMD": sample()}, sim.now, [], set())[0]
    worker.submit(plan, sim.now)
    assert len(sim.orders) == 3 and worker.book.day(sim.now)["count"] == 0
    return sim, worker, plan


def test_expiry_and_duplicate_protection(tmp_path, monkeypatch):
    from src.paper_desk.ledger import Blocked

    sim, worker, p = submitted(tmp_path, monkeypatch)
    with pytest.raises(Blocked):
        worker.submit(p, sim.now)
    sim.now += timedelta(minutes=5)
    assert worker.manage() == "Cancelling"  # parent first
    assert worker.manage() == "Cancelling"  # children after acknowledgement
    assert worker.manage() == "Unfilled"
    assert len(sim.orders) == 3 and not worker.book.active()
    assert worker.book.day(sim.now)["count"] == 0


def test_early_flatten_waits_for_cancels_and_actual_fees(tmp_path, monkeypatch):
    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, p.qty, 100.75)
    assert worker.manage() == "Protected"
    sim.now = sim.now.replace(hour=12, minute=45)
    sim.ib.cancelOrder = lambda order: None
    worker.manage()
    assert len(sim.orders) == 3
    for t in sim.orders[1:]:
        sim.cancel(t.order)
    worker.manage()
    assert sim.orders[-1].order.orderType == "MKT"
    worker.manage()
    assert len(sim.orders) == 4
    sim.fill(3, p.qty, 101.75)
    worker.manage()
    assert not worker.book.active()
    assert worker.book.day(sim.now)["net"] == 100 * p.qty - 200


def test_partial_and_lost_stop_drain_only_owned_quantity(tmp_path, monkeypatch):
    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, 2, 100.75)
    assert worker.manage() == "Cancelling"
    assert worker.manage() == "Cancelling"
    assert worker.manage() == "Exit pending"
    assert sim.orders[-1].order.totalQuantity == 2 and sim.orders[-1].order.action == "SELL"


def test_unknown_submission_and_foreign_order_never_retry(tmp_path, monkeypatch):
    from src.paper_desk.ledger import Blocked

    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.orders[0].order.clientId = 1
    with pytest.raises(Blocked):
        worker.manage()
    assert len(sim.orders) == 3 and all(t.orderStatus.status == "Submitted" for t in sim.orders)
    sim.orders.clear()
    with pytest.raises(Blocked):
        worker.manage()
    with pytest.raises(Blocked):
        worker.submit(p, sim.now)
    assert not sim.orders


def test_missing_stop_and_late_commissions(tmp_path, monkeypatch):
    from src.paper_desk.ledger import Blocked

    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, p.qty, 100.75)
    sim.cancel(sim.orders[2].order)
    assert worker.manage() == "Cancelling"
    assert worker.manage() == "Exit pending"
    sim.fill(3, p.qty, 99.75)
    sim.fills[-1].commissionReport.execId = ""
    with pytest.raises(Blocked):
        worker.manage()
    assert worker.book.active()
    sim.fills[-1].commissionReport.execId = "3"
    assert worker.manage() == "Closed"
    assert worker.book.day(sim.now)["net"] == -100 * p.qty - 200


def test_tick_scans_once_then_prioritizes_open_risk(tmp_path, monkeypatch):
    from src.paper_desk.runner import cycle

    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, p.qty, 100.75)
    assert cycle(worker, {})["status"] == "Protected"
    sim.fill(1, p.qty, 103.50)
    sim.cancel(sim.orders[2].order)
    assert cycle(worker, {})["status"] == "Closed"
    sim.now += timedelta(minutes=5)
    calls = []
    monkeypatch.setattr(worker, "load", lambda at: (calls.append(at) or ({}, ["AMD"])))
    cache = {}
    assert cycle(worker, cache)["status"] == "No current bars"
    cycle(worker, cache)
    assert len(calls) == 1 and len(sim.orders) == 3


def test_local_monitor_is_read_only(tmp_path):
    from src.paper_desk.monitor import view
    from src.paper_desk.market import publish

    assert view(tmp_path)["worker"] is None
    publish(tmp_path / "worker.json", {"at": "2026-01-01T10:00:00-05:00", "status": "Protected"})
    result = view(tmp_path)
    assert result["worker"]["stale"] and result["read_only"]


def test_cli_and_dashboard_never_autoarm(tmp_path, monkeypatch):
    import subprocess, sys
    from src.paper_desk.monitor import app, home

    assert all(route.methods == {"GET"} for route in app.routes)
    assert b"Paper Desk" in home().body
    proc = subprocess.run([sys.executable, "-B", "-m", "src.paper_desk", "paper"], capture_output=True)
    assert proc.returncode == 2 and b"--session" in proc.stderr


def test_broker_scan_to_target_roundtrip_and_forming_bar_exclusion(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from src.paper_desk import broker
    from src.paper_desk.runner import cycle

    sim, worker, p = submitted(tmp_path, monkeypatch)
    # Reset to a separate, clean paper simulator session before scanning.
    from src.paper_desk.ledger import Book

    worker.book = Book(tmp_path / "new.db")
    sim.orders.clear()
    sim.ib.sleep = lambda delay: None
    sim.ib.reqHistoricalData = lambda *args, **kwargs: [
        SimpleNamespace(
            date=b.at,
            open=b.open / 100,
            high=b.high / 100,
            low=b.low / 100,
            close=b.close / 100,
            volume=b.volume,
        )
        for b in sample()
    ] + [SimpleNamespace(date=sim.now)]
    monkeypatch.setattr(broker, "universe", lambda: ["AMD"])
    cache = {}
    report = cycle(worker, cache)
    assert report["scanned"] == 1 and len(sim.orders) == 3
    sim.fill(0, p.qty, 100.75)
    assert cycle(worker, cache)["status"] == "Protected"
    sim.fill(1, p.qty, p.target / 100)
    sim.cancel(sim.orders[2].order)
    closed = cycle(worker, cache)["day"]
    assert closed["net"] == (p.target - 10075) * p.qty - 200 and closed["passed"] is True


def test_halt_does_not_strip_protection_on_foreign_conflict(tmp_path, monkeypatch):
    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, p.qty, 100.75)
    monkeypatch.setattr(worker, "halted", lambda: True)
    sim.orders[1].order.account = "U123"
    from src.paper_desk.ledger import Blocked

    with pytest.raises(Blocked):
        worker.manage()
    assert sim.orders[2].orderStatus.status == "Submitted"


def test_no_connection_without_separate_permission(tmp_path, monkeypatch):
    from src.paper_desk import broker
    from src.paper_desk.ledger import Blocked, Book

    monkeypatch.delenv("PAPER_DESK_ENABLE", raising=False)
    monkeypatch.setattr(broker, "IBKRClient", lambda: pytest.fail("broker touched"))
    with pytest.raises(Blocked):
        broker.connect(Book(tmp_path / "state.db"), "2026-12-31")


def test_tampered_or_uncertain_open_order_not_dropped(tmp_path, monkeypatch):
    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, p.qty, 100.75)
    sim.orders[2].orderStatus.remaining = 1
    assert worker.manage() != "Protected"


def test_calendar_ranges_and_daily_goal():
    from src.paper_desk.engine import closing, entry_window, ET
    from src.paper_desk.replay import score

    assert closing(date(2027, 11, 26)).hour == 13
    assert closing(date(2027, 7, 5)) is None
    assert not entry_window(datetime(2027, 11, 26, 12, 0, tzinfo=ET))
    assert not score([{"pnl": p} for p in [1, 1, 1, -1, -5]])["passed"]
    assert score([{"pnl": p} for p in [5, 1, 1, -1, -5]])["passed"]
    assert score([])["passed"] is None


@pytest.mark.parametrize("status,reported", [("Filled", 0), ("Cancelled", 2), ("ApiCancelled", 1)])
def test_unmatched_parent_fill_never_releases_risk(tmp_path, monkeypatch, status, reported):
    from src.paper_desk.ledger import Blocked, Book

    sim, worker, p = submitted(tmp_path, monkeypatch)
    for trade in sim.orders:
        sim.cancel(trade.order)
    sim.orders[0].orderStatus.status = status
    sim.orders[0].orderStatus.filled = reported
    with pytest.raises(Blocked):
        worker.manage()
    assert Book(tmp_path / "state.db").day(sim.now)["held"] == p.risk
    assert len(sim.orders) == 3


def test_target_fill_ahead_of_position_snapshot_never_sends_second_sell(tmp_path, monkeypatch):
    from src.paper_desk.ledger import Blocked

    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, p.qty, p.entry / 100)
    sim.orders[1].orderStatus.status = "Filled"
    sim.cancel(sim.orders[2].order)
    with pytest.raises(Blocked):
        worker.manage()
    assert len(sim.orders) == 3 and worker.book.active()["exit_id"] is None
    sim.fill(1, p.qty, p.target / 100)
    assert worker.manage() == "Closed"
    assert worker.book.day(sim.now)["count"] == 1


def test_missing_parent_cannot_strip_children(tmp_path, monkeypatch):
    from src.paper_desk.ledger import Blocked

    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, 2, p.entry / 100)
    sim.orders.pop(0)
    with pytest.raises(Blocked):
        worker.manage()
    assert all(t.orderStatus.status == "Submitted" for t in sim.orders)
    assert worker.book.day(sim.now)["held"] == p.risk


def test_flat_snapshot_without_stop_cancellation_is_not_closed(tmp_path, monkeypatch):
    from src.paper_desk.ledger import Blocked

    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, p.qty, p.entry / 100)
    sim.fill(1, p.qty, p.target / 100)
    lost = sim.orders.pop()
    with pytest.raises(Blocked):
        worker.manage()
    assert worker.book.day(sim.now)["net"] is None
    lost.orderStatus.status = "ApiCancelled"
    sim.orders.append(lost)
    assert worker.manage() == "Closed"


def test_terminal_evidence_rechecked_right_before_liquidation(tmp_path, monkeypatch):
    from src.paper_desk.ledger import Blocked

    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, p.qty, p.entry / 100)
    for t in sim.orders[1:]:
        sim.cancel(t.order)

    def changed(*args):
        sim.orders[1].orderStatus.status = "Filled"
        return sim.contract

    monkeypatch.setattr(worker, "contract", changed)
    with pytest.raises(Blocked):
        worker.manage()
    assert len(sim.orders) == 3 and worker.book.active()["exit_id"] is None


def test_restart_with_partial_target_reconciles_only_residual(tmp_path, monkeypatch):
    from src.paper_desk.ledger import Book

    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, p.qty, p.entry / 100)
    sim.fill(1, 2, p.target / 100)
    assert worker.manage() == "Cancelling"
    assert worker.manage() == "Exit pending"
    worker.book.db.close()
    worker.book = Book(tmp_path / "state.db")
    assert worker.book.active()["exit_qty"] == p.qty - 2
    assert worker.manage() == "Exit pending" and len(sim.orders) == 4
    sim.fill(3, p.qty - 2, p.entry / 100)
    sim.ib.trades = lambda: sim.orders[1:3]  # Fully filled parent and exit predate reconnect.
    assert worker.manage() == "Closed"
    assert worker.book.day(sim.now)["net"] == 2 * (p.target - p.entry) - 300


@pytest.mark.parametrize("field,value", [("action", "BUY"), ("totalQuantity", 99), ("orderType", "LMT")])
def test_changed_exit_is_not_a_valid_pending_liquidation(tmp_path, monkeypatch, field, value):
    from src.paper_desk.ledger import Blocked

    sim, worker, p = submitted(tmp_path, monkeypatch)
    sim.fill(0, p.qty, p.entry / 100)
    for trade in sim.orders[1:]:
        sim.cancel(trade.order)
    assert worker.manage() == "Exit pending"
    setattr(sim.orders[-1].order, field, value)
    with pytest.raises(Blocked):
        worker.manage()
    assert len(sim.orders) == 4 and worker.book.active()["exit_qty"] == p.qty
