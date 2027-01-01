"""LP/PRB paper worker: pinned ledger, state machine, bracket lifecycle — offline.

No sockets: the ORB Sim harness (test_paper_desk) is reused with the LP/PRB
dedicated client id. These tests are the pre-registration contract for the
forward-validation worker: sizing follows the research conventions, brackets
carry GTC overnight protection, and every unsafe state blocks instead of
guessing.
"""

from datetime import datetime
from types import SimpleNamespace

import pytest

from src.paper_desk.engine import ET, Plan
from src.paper_desk.ledger import Blocked
from src.paper_desk import lp_prb
from test_paper_desk import Sim

DAY = "2026-12-24"
OPEN_945 = datetime(2026, 12, 24, 9, 45, tzinfo=ET)
CONFIG = {"rr": 2.0, "strategies": ["LP2", "PRB2"], "side": "LONG",
          "capital_cents": 500_000, "universe_fingerprint": "testfp",
          "detector": "test"}


class LpSim(Sim):
    """Sim variant stamped with the LP/PRB dedicated client id (124)."""

    CID = 124

    def place(self, contract, order):
        trade = super().place(contract, order)
        trade.order.clientId = self.CID
        return trade

    def fill(self, i, qty, price):
        from ib_insync import CommissionReport, Execution, Fill, Position

        t = self.orders[i]
        o = t.order
        t.orderStatus.filled += qty
        t.orderStatus.remaining -= qty
        if not t.orderStatus.remaining:
            t.orderStatus.status = "Filled"
        e = Execution(
            execId=str(i), orderId=o.orderId, orderRef=o.orderRef,
            clientId=self.CID, acctNumber="DU123", shares=qty,
            side="BOT" if i == 0 else "SLD", price=price, time=self.now,
        )
        self.fills.append(
            Fill(t.contract, e, CommissionReport(execId=str(i), commission=1, currency="USD"),
                 self.now)
        )
        held = sum(f.execution.shares * (1 if f.execution.side == "BOT" else -1)
                   for f in self.fills)
        self.pos = [Position("DU123", t.contract, held, 100)] if held else []


def lp_env(tmp_path, monkeypatch, *, now=OPEN_945):
    sim = LpSim()
    sim.now = now
    client = SimpleNamespace(
        ib=sim.ib,
        get_account_identity=lambda: dict(
            environment="paper", managed_accounts=["DU123"], summary_accounts=["DU123"],
            account_id="DU123", paper_verified=True,
        ),
    )
    book = lp_prb.LPPrBBook(tmp_path / "lp.db", config=CONFIG)
    worker = lp_prb.LPPrBWorker(client, "DU123", 124, book, lambda: sim.now)
    monkeypatch.setattr(worker, "contract", lambda *a, **k: sim.contract)
    monkeypatch.setattr(worker, "quote", lambda c: (sim.now, 100.74, 100.75))
    monkeypatch.setattr(worker, "halted", lambda: False)
    return sim, worker, book


def add_plan(book, symbol="AMD", day=DAY, stop_c=9975, strategy="LP2", score=1.0):
    assert book.plan_insert(entry_day=day, symbol=symbol, stamp=f"scan-{day}-{symbol}",
                            data={"strategy": strategy, "signal_date": day, "scan_date": day,
                                  "level_c": 10050, "stop_c": stop_c, "score": score})
    return [r for r in book.rows() if r["symbol"] == symbol and r["day"] == day][0]


def enter(worker, book, sim, item, cache=None):
    """Drive one PLANNED row through the entry phase at the observed open."""
    sim.ib.reqHistoricalData = lambda *a, **k: [SimpleNamespace(date=sim.now, open=100.75)]
    worker._try_enter(book, item, sim.now, cache if cache is not None else {})


# -- ledger pins and plan rows ------------------------------------------------


def test_config_pin_and_sleeve(tmp_path):
    lp_prb.LPPrBBook(tmp_path / "lp.db", config=CONFIG)
    lp_prb.LPPrBBook(tmp_path / "lp.db").pin(CONFIG)  # identical config re-pins fine
    with pytest.raises(Blocked, match="Pinned config"):
        lp_prb.LPPrBBook(tmp_path / "lp.db").pin({**CONFIG, "rr": 2.5})
    with pytest.raises(Blocked, match="5,000"):
        lp_prb.LPPrBBook(tmp_path / "other.db", capital=1_000_000)


def test_fingerprints_are_stable_and_sensitive():
    cfg = lp_prb.current_config(["AMD", "TSLA"])
    fp = lp_prb.config_fingerprint(cfg)
    assert fp == lp_prb.config_fingerprint(dict(cfg))
    assert fp != lp_prb.config_fingerprint({**cfg, "rr": 2.5})
    assert lp_prb.universe_fingerprint(["AMD", "TSLA"]) == \
        lp_prb.universe_fingerprint(["AMD", "TSLA"])


def test_plan_insert_is_idempotent_per_day(tmp_path):
    book = lp_prb.LPPrBBook(tmp_path / "lp.db", config=CONFIG)
    assert book.plan_insert(entry_day=DAY, symbol="AMD", stamp="s1", data={"strategy": "LP2"})
    assert not book.plan_insert(entry_day=DAY, symbol="AMD", stamp="s2",
                                data={"strategy": "PRB2"})
    rows = book.rows()
    assert len(rows) == 1 and rows[0]["strategy"] == "LP2"
    assert book.plan_insert(entry_day="2026-12-28", symbol="AMD", stamp="s3",
                            data={"strategy": "LP2"})
    assert len(book.rows()) == 2


# -- reservation gates ---------------------------------------------------------


def test_reserve_gates(tmp_path):
    book = lp_prb.LPPrBBook(tmp_path / "lp.db", config=CONFIG)
    item = add_plan(book)
    now = OPEN_945
    good = Plan("AMD", 10075, 9975, 10275, 22)  # rr exactly 2.0
    with pytest.raises(Blocked, match="rr 2.0"):
        book.reserve(now, item, Plan("AMD", 10075, 9975, 10175, 22), 4391, [1, 2, 3], 10077)
    with pytest.raises(Blocked, match="window"):
        book.reserve(now.replace(hour=10), item, good, 4391, [1, 2, 3], 10077)
    with pytest.raises(Blocked, match="IDs"):
        book.reserve(now, item, good, 4391, [1, 2], 10077)
    with pytest.raises(Blocked, match="Risk limit"):
        book.reserve(now, item, Plan("AMD", 10075, 9975, 10275, 100), 4391, [1, 2, 3], 10077)
    reserved = book.reserve(now, item, good, 4391, [1, 2, 3], 10077)
    assert reserved["state"] == "RESERVED" and reserved["risk"] == 2444
    with pytest.raises(Blocked, match="Concurrent"):  # stale-state CAS guard
        book.reserve(now, item, good, 4391, [4, 5, 6], 10077)


# -- sizing conventions --------------------------------------------------------


def test_size_plan_follows_research_conventions():
    day = {"remaining": 25000, "cash": 500000}
    plan, reason = lp_prb.size_plan("AMD", 9975, 10075, day)
    assert reason is None and plan.qty == 22  # min((2500-200)//102, (500000-200)//10075)
    assert plan.entry == 10075 and plan.stop == 9975 and plan.target == 10275
    assert plan.risk == 2444  # (gap+SLIP)*qty + FEES
    assert plan.target - plan.entry == 2 * (plan.entry - plan.stop)
    assert lp_prb.size_plan("AMD", 10100, 10075, day) == (None, "opening_gap_through_stop")
    assert lp_prb.size_plan("AMD", 9975, 10075, {"remaining": 100, "cash": 500000}) == \
        (None, "size_zero")


# -- pure state machine --------------------------------------------------------


def test_decide_item_state_matrix():
    decide = lp_prb.decide_item_state
    now = OPEN_945
    item = {"state": "WORKING", "qty": 22, "ids": [11, 12, 13]}
    base = dict(bought=0, sold=0, held=0, legs_working=set(), net=None, deadline=False)

    def obs(**kw):
        return {**base, **kw}

    full = obs(bought=22, held=22, legs_working={12, 13})
    sold_out = obs(bought=22, sold=22, held=0, net=4200)
    assert decide({"state": "PLANNED"}, obs(), now, False) == ("hold", {})
    assert decide(item, obs(), now, False) == ("hold", {})
    assert decide(item, obs(deadline=True), now, False) == ("cancel_then_void", {})
    assert decide(item, full, now, False) == ("mark_holding", {})
    assert decide(item, obs(bought=22, held=22), now, False) == ("drain_exit", {})
    assert decide(item, obs(bought=22, held=22, legs_working={12}), now, False) == ("hold", {})
    assert decide(item, obs(bought=10, held=10, deadline=True), now, False) == ("drain_exit", {})
    holding = {**item, "state": "HOLDING"}
    assert decide(holding, full, now, False) == ("hold", {})
    assert decide(holding, obs(bought=22, held=22), now, False) == ("drain_exit", {})
    assert decide(holding, sold_out, now, False) == ("close", {"pnl": 4200})
    assert decide(holding, {**sold_out, "net": None}, now, False) == ("hold", {})
    exiting = {**item, "state": "EXITING"}
    assert decide(exiting, sold_out, now, False) == ("close", {"pnl": 4200})
    assert decide(exiting, {**sold_out, "net": None}, now, False) == ("hold", {})
    # Halt drains held exposure, cancels unfilled, never touches plans —
    # but a flat item with settled P&L is closed, not voided.
    assert decide(holding, full, now, True) == ("drain_exit", {})
    assert decide({**item, "state": "EXITING"}, sold_out, now, True) == ("close", {"pnl": 4200})
    assert decide(item, obs(), now, True) == ("cancel_then_void", {})
    assert decide({"state": "PLANNED"}, obs(), now, True) == ("hold", {})
    assert decide({"state": "CLOSED"}, obs(), now, False) == ("hold", {})


# -- broker lifecycle (offline Sim) --------------------------------------------


def test_entry_to_target_roundtrip(tmp_path, monkeypatch):
    sim, worker, book = lp_env(tmp_path, monkeypatch)
    item = add_plan(book)
    cache = {}
    enter(worker, book, sim, item, cache)
    assert not cache.get("errors")
    assert len(sim.orders) == 3
    parent, target, stop = sim.orders
    assert parent.order.orderType == "LMT" and parent.order.tif == "DAY"
    assert target.order.orderType == "LMT" and target.order.tif == "GTC"
    assert stop.order.orderType == "STP" and stop.order.tif == "GTC"
    assert all(t.order.orderRef == item["ref"] and t.order.clientId == 124 for t in sim.orders)
    row = [r for r in book.rows() if r["state"] == "WORKING"][0]
    assert row["lmt"] == 10077 and row["risk"] == 2444 and row["qty"] == 22
    sim.fill(0, 22, 100.75)
    assert worker.manage() == "Holding overnight"
    sim.fill(1, 22, 102.75)
    sim.cancel(sim.orders[2].order)  # IBKR cancels the sibling leg on an OCO fill
    assert worker.manage() == "Closed (TARGET)"
    closed = [r for r in book.rows() if r["state"] == "CLOSED"][0]
    assert closed["pnl"] == 4200 and closed["exit"] == "TARGET"
    assert book.scorecard(sim.now)["month"] == {
        "trades": 1, "wins": 1, "win_pct": 100.0, "net_usd": 42.0}
    day = book.day(sim.now)
    assert day["net_today"] == 4200 and day["remaining"] == 25000 and day["attempts"] == 1


def test_deadline_cancels_unfilled_and_skips_planned(tmp_path, monkeypatch):
    sim, worker, book = lp_env(tmp_path, monkeypatch)
    item = add_plan(book)
    enter(worker, book, sim, item)
    add_plan(book, symbol="TSLA", stop_c=9000)
    sim.now = sim.now.replace(hour=10, minute=0)
    worker._entry_phase(book, sim.now, {})
    skipped = [r for r in book.rows() if r["symbol"] == "TSLA"][0]
    assert skipped["state"] == "SKIPPED" and skipped["reason"] == "entry window closed"
    assert worker.manage() == "Cancelled (unfilled)"
    row = [r for r in book.rows() if r["symbol"] == "AMD"][0]
    assert row["state"] == "VOID"
    assert all(t.orderStatus.status == "Cancelled" for t in sim.orders)


def test_halt_drains_position_to_market_exit(tmp_path, monkeypatch):
    sim, worker, book = lp_env(tmp_path, monkeypatch)
    item = add_plan(book)
    enter(worker, book, sim, item)
    sim.fill(0, 22, 100.75)
    assert worker.manage() == "Holding overnight"
    monkeypatch.setattr(worker, "halted", lambda: True)
    assert worker.manage() == "Exit pending"
    assert sim.orders[-1].order.orderType == "MKT" and sim.orders[-1].order.action == "SELL"
    assert sim.orders[-1].order.totalQuantity == 22
    exited = [r for r in book.rows() if r["state"] == "EXITING"][0]
    assert exited["exit_id"] == sim.orders[-1].order.orderId and exited["exit_qty"] == 22
    sim.fill(3, 22, 99.00)
    assert worker.manage() == "Closed (EXIT)"
    closed = [r for r in book.rows() if r["state"] == "CLOSED"][0]
    assert closed["pnl"] == -4050 and closed["exit"] == "EXIT"


def test_execution_totals_window_is_multiday(tmp_path, monkeypatch):
    from ib_insync import CommissionReport, Execution, Fill

    later = datetime(2026, 12, 28, 10, 0, tzinfo=ET)  # Monday after the holiday
    sim, worker, book = lp_env(tmp_path, monkeypatch, now=later)
    item = {"ref": "PLP-2026-12-24-AMD", "ids": [11, 12, 13], "con_id": 4391,
            "qty": 22, "entry_day": DAY, "day": DAY, "exit_id": None}

    def fill(order_id, side, price, when, exec_id):
        e = Execution(execId=exec_id, orderId=order_id, orderRef=item["ref"], clientId=124,
                      acctNumber="DU123", shares=22, side=side, price=price, time=when)
        return Fill(sim.contract, e,
                    CommissionReport(execId=exec_id, commission=1, currency="USD"), when)

    day1 = datetime(2026, 12, 24, 9, 45, tzinfo=ET)
    buys = [fill(11, "BOT", 100.75, day1, "b1")]
    sells = [fill(12, "SLD", 102.75, later, "s1")]
    sim.fills.extend(buys + sells)  # commission reports live on the feed
    quantities, bought, sold, net = worker.execution_totals(item, buys + sells)
    assert (bought, sold, net) == (22, 22, 4200)
    assert quantities == {11: 22, 12: 22, 13: 0}
    before = fill(11, "BOT", 100.75, datetime(2026, 12, 23, 9, 45, tzinfo=ET), "b0")
    with pytest.raises(Blocked, match="Execution conflict"):
        worker.execution_totals(item, [before] + buys + sells)


def test_unowned_execution_blocks(tmp_path, monkeypatch):
    from ib_insync import CommissionReport, Execution, Fill

    sim, worker, book = lp_env(tmp_path, monkeypatch)
    item = add_plan(book)
    enter(worker, book, sim, item)
    row = [r for r in book.rows() if r["state"] == "WORKING"][0]

    def fake(ref, order_id, client_id, exec_id):
        e = Execution(execId=exec_id, orderId=order_id, orderRef=ref, clientId=client_id,
                      acctNumber="DU123", shares=1, side="BOT", price=100.75, time=sim.now)
        return Fill(sim.contract, e,
                    CommissionReport(execId=exec_id, commission=0, currency="USD"), sim.now)

    sim.fills.append(fake("PLP-2026-12-24-TSLA", 999, 124, "x1"))  # unknown PL ref
    with pytest.raises(Blocked, match="Unowned"):
        worker.session_executions()
    sim.fills.pop()
    sim.fills.append(fake(row["ref"], 999, 124, "x2"))  # known ref, foreign order id
    with pytest.raises(Blocked, match="Unowned"):
        worker.session_executions()
    sim.fills.pop()
    sim.fills.append(fake(row["ref"], row["ids"][0], 77, "x3"))  # foreign client: ignored
    assert worker.session_executions() == []


# -- nightly scan pipeline -----------------------------------------------------


def test_scan_pipeline_is_idempotent_and_fail_closed(tmp_path, monkeypatch):
    published = {}
    monkeypatch.setattr(lp_prb, "universe", lambda: ["AMD", "TSLA", "BAD"])
    monkeypatch.setattr(lp_prb, "pinned_contracts",
                        lambda: {"AMD": 4391, "TSLA": 27014, "BAD": 1})

    def fake_signals(symbol, as_of):
        if symbol == "BAD":
            raise ValueError("detector exploded")
        if symbol == "TSLA":
            # stale bar cache: the frame's last bar trails the scan date →
            # the setup's entry session already passed → must not be planned
            return [
                {"symbol": symbol, "strategy": "LP2", "entry_day": "2026-12-23",
                 "signal_date": "2026-12-22", "level_c": 10050, "stop_c": 9975,
                 "score": 3.0, "status": "READY"},
            ]
        return [
            {"symbol": symbol, "strategy": "LP2", "entry_day": as_of,
             "signal_date": as_of, "level_c": 10050,
             "stop_c": 9975, "score": 2.0, "status": "READY"},
            {"symbol": symbol, "strategy": "PRB2", "entry_day": as_of,
             "signal_date": as_of, "level_c": 10040,
             "stop_c": 9960, "score": 1.0, "status": "READY"},
        ]

    monkeypatch.setattr(lp_prb, "canonical_signals", fake_signals)
    monkeypatch.setattr(lp_prb, "publish", lambda path, payload: published.update(payload))
    book_path = tmp_path / "scan.db"
    first = lp_prb.run_scan(DAY, book_path=book_path)
    assert first["planned"] == 1
    assert first["planned_rows"][0]["strategy"] == "LP2"  # best score wins per symbol
    assert len(first["errors"]) == 1 and first["errors"][0]["symbol"] == "BAD"
    assert first["entry_date"] > DAY
    assert lp_prb.closing(datetime.fromisoformat(first["entry_date"]).date()) is not None
    assert published["planned"] == 1

    second = lp_prb.run_scan(DAY, book_path=book_path)
    assert second["planned"] == 0 and "AMD" in second["superseded"]
    book = lp_prb.LPPrBBook(book_path)
    rows = [r for r in book.rows() if r["state"] == "PLANNED"]
    assert len(rows) == 1 and rows[0]["symbol"] == "AMD"
    assert rows[0]["superseded"] == ["PRB2"]
    assert rows[0]["day"] == first["entry_date"]


# -- session gate and monitor surface ------------------------------------------


def test_run_session_refuses_non_session():
    with pytest.raises(Blocked, match="session"):
        lp_prb.run_session("2027-01-02")


def test_monitor_exposes_lp_prb(tmp_path):
    from src.paper_desk.market import publish
    from src.paper_desk.monitor import view

    assert view(tmp_path)["lp-prb"] is None
    now = datetime.now(ET)
    publish(tmp_path / "lp-prb.json",
            {"schema": "lp-prb-worker-v1", "at": now.isoformat(), "status": "Flat",
             "day": {}, "rows": [], "open_positions": [], "scorecard": {}, "errors": []})
    publish(tmp_path / "lp-prb-scan.json", {"schema": "lp-prb-scan-v1", "planned": 2})
    result = view(tmp_path)
    assert result["lp-prb"]["status"] == "Flat" and not result["lp-prb"]["stale"]
    assert result["lp-prb-scan"]["planned"] == 2