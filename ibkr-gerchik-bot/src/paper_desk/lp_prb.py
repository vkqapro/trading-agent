"""LP/PRB daily-strategy Paper worker: bracket orders on IBKR Paper only.

Strategy: Gerchik LP2/PRB2 LONG pullback/reclaim entries detected on daily bars
through the production scanner adapter (``evaluate_symbol_canonical`` — the same
entry point the live scanner uses). Research verdict 2027-01-01
(``docs/STRATEGY_RESEARCH_RESULTS_2027.md``): the family does NOT clear the
>50% net win-rate gate. This worker is the pre-registered forward-validation
vehicle for the two candidate families; it generates fresh out-of-sample
evidence, it does not assume an edge.

Pinned configuration (the ledger refuses any mismatch on restart):
  rr = 2.0 · strategies = (LP2, PRB2) · LONG · $5,000 sleeve · configured
  universe fingerprint · detector = market-screener canonical path.

Order model (research conventions, ``trading_research/strategy_research_2027``):
  * nightly ``lp-prb-scan`` records PLANNED rows (no orders, no TWS);
  * during the session each PLANNED row is sized at the observed session open
    with the engine formulas: budget = 5% daily ($250), per-trade cap = 0.5%
    ($25), qty = min((cap − FEES)//(gap+SLIP), (cash − FEES)//open), target =
    open + ceil(rr·gap), FEES = $2/round trip, SLIP = 2¢/share;
  * parent = BUY limit (open + SLIP) DAY RTH; bracket exits = SELL stop-market
    and SELL limit at the 2R target, both GTC so protection persists overnight;
  * unfilled parents are cancelled at 10:00 ET (one attempt per symbol per day,
    MAX_ATTEMPTS = 10/day); partial fills drain to a market exit;
  * the worker never flattens by design — close evidence records open positions
    and working brackets instead of a flat check.

Shared-account safety (inherited philosophy from broker.py): dedicated client id
(default 124, ``PAPER_DESK_LP_PRB_CLIENT_ID``), ``PL`` order-ref namespace,
ownership checked on every execution, foreign PD/PL orders or unexplained
positions block, HALT drains all exposure, unknown state never implies a retry.

Read-only tools (scan, monitor) never import this module's submit path.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import sqlite3
import sys
from dataclasses import asdict
from datetime import datetime, time, timedelta
from pathlib import Path

import pandas as pd

from src.symbol_universe import load_stock_symbols

from .broker import Paper, connect
from .engine import ET, FEES, MAX_ATTEMPTS, SLIP, Plan, budget, closing, size
from .ledger import Blocked, require
from .market import ROOT, STATE, cents, publish

# --------------------------------------------------------------------------
# Pinned research configuration. Changing any of this requires a NEW ledger
# file (new experiment); results are never pooled across rule changes.
# --------------------------------------------------------------------------

RR = 2.0
STRATEGIES = ("LP2", "PRB2")
SLEEVE_CENTS = 500_000  # $5,000 — the researched sleeve; the only supported size
REF_PREFIX = "PL"
ENTRY_OPEN = time(9, 31)
ENTRY_DEADLINE = time(10, 0)
MIN_BARS_FOR_SCAN = 60
SCAN_SCHEMA = "lp-prb-scan-v1"
WORKER_SCHEMA = "lp-prb-worker-v1"
CLOSE_SCHEMA = "lp-prb-close-v1"
LEDGER_STATES_OPEN = ("PLANNED", "RESERVED", "WORKING", "HOLDING", "DRAIN", "EXITING")
CLOSED_STATES = ("CLOSED", "VOID", "SKIPPED")

BARS = ROOT / "memory" / "bars"
ENGINE_ROOT = ROOT / "backtest_engine_v24.4"
CLASSIFICATIONS = ROOT / "runtime" / "stock_sector_classifications.json"


def universe() -> list[str]:
    return sorted(set(load_stock_symbols()))


def universe_fingerprint(symbols: list[str]) -> str:
    return hashlib.sha256("\n".join(symbols).encode()).hexdigest()[:16]


def pinned_contracts() -> dict[str, int]:
    """Symbols with an IBKR ContractDetails pin (fail-closed: unpinned = skip)."""
    try:
        cache = json.loads(CLASSIFICATIONS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for symbol, row in (cache.get("symbols") or {}).items():
        if row.get("symbol") == symbol and row.get("source") == "IBKR ContractDetails":
            con_id = row.get("con_id")
            if isinstance(con_id, int) and con_id > 0:
                out[symbol] = con_id
    return out


def current_config(symbols: list[str] | None = None) -> dict:
    symbols = symbols if symbols is not None else universe()
    return {
        "rr": RR,
        "strategies": list(STRATEGIES),
        "side": "LONG",
        "capital_cents": SLEEVE_CENTS,
        "universe_fingerprint": universe_fingerprint(symbols),
        "detector": "market-screener-lp-prb-strategy-2",
    }


def config_fingerprint(config: dict) -> str:
    return hashlib.sha256(
        json.dumps(config, sort_keys=True).encode()
    ).hexdigest()[:16]


# --------------------------------------------------------------------------
# Ledger — separate file, pinned config, multiple concurrent reservations.
# States: PLANNED → RESERVED → WORKING → HOLDING → CLOSED | VOID | SKIPPED,
# with DRAIN → EXITING for halts/partial fills/protection loss.
# --------------------------------------------------------------------------


class LPPrBBook:
    def __init__(self, path: Path, *, capital: int = SLEEVE_CENTS, config: dict | None = None):
        require(capital == SLEEVE_CENTS, "LP/PRB worker supports the $5,000 sleeve only")
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS orders(
            ref TEXT PRIMARY KEY, day TEXT NOT NULL, symbol TEXT NOT NULL,
            stamp TEXT NOT NULL UNIQUE, data TEXT NOT NULL, state TEXT NOT NULL,
            pnl INTEGER, UNIQUE(day,symbol))"""
        )
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS config(
            id INTEGER PRIMARY KEY CHECK (id = 1), fingerprint TEXT NOT NULL,
            config TEXT NOT NULL)"""
        )
        if config is not None:
            self.pin(config)
        self.capital = capital

    def pin(self, config: dict):
        fp = config_fingerprint(config)
        row = self.db.execute("SELECT fingerprint FROM config WHERE id=1").fetchone()
        if row is None:
            self.db.execute("INSERT INTO config VALUES (1, ?, ?)",
                            (fp, json.dumps(config, sort_keys=True)))
        else:
            require(
                row[0] == fp,
                "Pinned config differs from this ledger; start a new ledger file for a new experiment",
            )
        self.db.commit()

    # -- writes -----------------------------------------------------------

    def plan_insert(self, *, entry_day: str, symbol: str, stamp: str, data: dict) -> bool:
        """Idempotent nightly planning row. True when newly inserted."""
        data = dict(data, symbol=symbol, entry_day=entry_day, stamp=stamp)
        try:
            with self.db:
                self.db.execute(
                    "INSERT INTO orders VALUES (?,?,?,?,?,?,NULL)",
                    (f"{REF_PREFIX}P-{entry_day}-{symbol}", entry_day, symbol, stamp,
                     json.dumps(data), "PLANNED"),
                )
            return True
        except sqlite3.IntegrityError:
            return False  # re-scan same day: the first plan wins (no silent replacement)

    def reserve(self, now: datetime, item: dict, plan: Plan, con_id: int, ids: list[int],
                lmt: int) -> dict:
        require(item["state"] == "PLANNED", "Reservation not from a plan")
        require(item["day"] == str(now.date()), "Plan is not for today")
        require(ENTRY_OPEN <= now.astimezone(ET).time() < ENTRY_DEADLINE, "Entry window closed")
        require(con_id > 0 and len(set(ids)) == len(ids) == 3 and min(ids) > 0,
                "Invalid instrument or order IDs")
        require(all(type(x) is int for x in (plan.qty, plan.stop, plan.entry, plan.target)),
                "Invalid bracket")
        require(plan.qty > 0 and 0 < plan.stop < plan.entry, "Invalid bracket")
        require(plan.target - plan.entry >= 2 * (plan.entry - plan.stop), "Bracket below rr 2.0")
        day = self.day(now)
        require(day["attempts"] < MAX_ATTEMPTS, "Attempt limit")
        require(plan.risk <= min(self.capital // 200, day["remaining"]), "Risk limit")
        require(plan.entry * plan.qty + FEES <= day["cash"], "Cash limit")
        new = dict(item, **asdict(plan), risk=plan.risk, ref=item["ref"], con_id=con_id,
                   ids=ids, lmt=lmt, stamp=now.isoformat(), state="RESERVED", exit_id=None)
        with self.db:
            result = self.db.execute(
                "UPDATE orders SET data=?,state=? WHERE ref=? AND state='PLANNED'",
                (json.dumps(new), "RESERVED", item["ref"]),
            )
            require(result.rowcount == 1, "Concurrent transition")
        return new

    def change(self, item: dict, state: str, pnl=None, **fields):
        new = dict(item, state=state, **fields)
        with self.db:
            result = self.db.execute(
                "UPDATE orders SET data=?,state=?,pnl=? WHERE ref=? AND state=?",
                (json.dumps(new), state, pnl, item["ref"], item["state"]),
            )
            require(result.rowcount == 1, "Concurrent transition")
        return new

    def finish(self, item: dict, pnl: int, **fields):
        self.change(item, "CLOSED", pnl, **fields)

    # -- reads ------------------------------------------------------------

    def rows(self):
        return [
            dict(json.loads(data), state=state, pnl=pnl, day=day, ref=ref)
            for ref, day, data, state, pnl in self.db.execute(
                "SELECT ref,day,data,state,pnl FROM orders ORDER BY stamp"
            )
        ]

    def actives(self):
        return [r for r in self.rows() if r["state"] in LEDGER_STATES_OPEN]

    def day(self, now: datetime):
        day = str(now.date())
        records = [r for r in self.rows() if r["day"] == day]
        closed = [r for r in records if r["state"] == "CLOSED"]
        reserved = sum(r["risk"] for r in records
                       if r["state"] in ("RESERVED", "WORKING", "HOLDING", "DRAIN", "EXITING"))
        realized_all = self.db.execute(
            "SELECT COALESCE(SUM(pnl),0) FROM orders WHERE state='CLOSED'"
        ).fetchone()[0]
        missing = self.db.execute(
            "SELECT COUNT(*) FROM orders WHERE state='CLOSED' AND pnl IS NULL"
        ).fetchone()[0]
        require(not missing, "Closed reservation missing realized P&L")
        closed_pnls = [r["pnl"] for r in closed]
        return dict(
            rows=records,
            attempts=sum(1 for r in records if r["state"] not in ("PLANNED", "SKIPPED")),
            remaining=budget(closed_pnls, reserved, capital=self.capital),
            cash=self.capital + min(0, realized_all),
            net_today=sum(closed_pnls),
            wins_today=sum(1 for p in closed_pnls if p > 0),
            closed_today=len(closed_pnls),
            planned_today=sum(1 for r in records if r["state"] == "PLANNED"),
            capital=self.capital,
        )

    def scorecard(self, now: datetime):
        closed = [r for r in self.rows() if r["state"] == "CLOSED"]
        month = [r for r in closed if str(r.get("closed_at", ""))[:7] == str(now.date())[:7]]

        def summarize(rows):
            pnls = [r["pnl"] for r in rows]
            n = len(pnls)
            wins = sum(1 for p in pnls if p > 0)
            return dict(trades=n, wins=wins,
                        win_pct=round(100.0 * wins / n, 2) if n else None,
                        net_usd=round(sum(pnls) / 100, 2) if n else 0.0)

        return {"month": summarize(month), "all_time": summarize(closed)}


# --------------------------------------------------------------------------
# Detector integration — production adapter, canonical path, as-of scan date.
# --------------------------------------------------------------------------


def _adapter():
    if str(ENGINE_ROOT) not in sys.path:
        sys.path.insert(0, str(ENGINE_ROOT))
    from scanner.adapters.lp_prb import evaluate_symbol_canonical

    return evaluate_symbol_canonical


def load_daily_frame(symbol: str) -> pd.DataFrame | None:
    for candidate in (symbol, symbol.replace(".", "_"), symbol.replace(".", " ")):
        path = BARS / f"{candidate}__daily.csv"
        if path.exists():
            with path.open(encoding="utf-8-sig", newline="") as fh:
                rows = list(csv.DictReader(fh))
            if not rows:
                return None
            data = pd.DataFrame(rows)[["date", "open", "high", "low", "close", "volume"]].copy()
            for col in ("open", "high", "low", "close", "volume"):
                data[col] = pd.to_numeric(data[col], errors="coerce")
            return (data.sort_values("date")
                    .drop_duplicates("date", keep="last")
                    .reset_index(drop=True))
    return None


def _cents(value):
    try:
        return cents(value)
    except (TypeError, ValueError, ArithmeticError):
        return None


def canonical_signals(symbol: str, as_of: str) -> list[dict]:
    """Normalized READY LONG plan candidates from the production adapter.

    ``entry_day`` is the frame's last bar (== ``as_of`` when the symbol's bar
    cache is current); ``signal_date`` is the signal-bar date (the frame's
    second-to-last bar — normally the trading day before ``as_of``, earlier
    when a symbol's cache has gaps). The canonical detector only ever
    evaluates the frame's last three bars.

    Fail-closed: any unexpected shape raises (recorded per symbol by the
    caller), never silently dropped.
    """
    evaluate = _adapter()
    frame = load_daily_frame(symbol)
    if frame is None or len(frame) < MIN_BARS_FOR_SCAN:
        return []
    out = []
    for strat in STRATEGIES:
        res = evaluate(symbol, strat, {"1D": frame}, "LONG", as_of=as_of,
                       params={"rr": RR, "equity": 5_000.0})
        # res.matched IS the READY contract: the adapter sets it only when the
        # inner signal status == "READY" (ScanStatus.ENTRY_SIGNAL); res.status is
        # the scan verdict enum ("entry_signal"/"no_signal"/...), never "READY".
        if not res.matched:
            continue
        sig, lvl, tp = res.signal or {}, res.level or {}, res.trade_plan or {}
        side = str(sig.get("side") or tp.get("side") or "LONG").upper()
        require(side == "LONG", f"{symbol}/{strat}: non-LONG signal from canonical path")
        stop_c = _cents(tp.get("stop_price", tp.get("stop")))
        level_c = _cents(lvl.get("price", tp.get("level_price")))
        entry_day = str(sig.get("entry_day") or "")[:10]
        signal_date = str(sig.get("date") or sig.get("signal_bar_date") or as_of)[:10]
        score = float((res.quality or {}).get("score") or sig.get("score") or 0.0)
        require(stop_c is not None and stop_c > 0 and level_c is not None and level_c > 0,
                f"{symbol}/{strat}: canonical signal missing level or stop")
        require(entry_day, f"{symbol}/{strat}: canonical signal missing entry_day")
        out.append({
            "symbol": symbol, "strategy": strat, "entry_day": entry_day,
            "signal_date": signal_date,
            "level_c": level_c, "stop_c": stop_c, "score": score, "status": "READY",
        })
    return out


# --------------------------------------------------------------------------
# Nightly scan — no broker, no TWS, no orders. Writes PLANNED rows.
# --------------------------------------------------------------------------


def _trading_days_around(day):
    """(scan_date, entry_date): the latest completed session and its successor."""
    now = datetime.now(ET)
    close_today = closing(day)
    if close_today and now.time() >= close_today.time():
        scan_date = day
    else:
        scan_date = day - timedelta(days=1)
    while scan_date.weekday() >= 5 or not closing(scan_date):
        scan_date -= timedelta(days=1)
    entry_date = scan_date + timedelta(days=1)
    while entry_date.weekday() >= 5 or not closing(entry_date):
        entry_date += timedelta(days=1)
    return scan_date.isoformat(), entry_date.isoformat()


def run_scan(scan_date: str | None = None, *, book_path: Path | None = None) -> dict:
    symbols = universe()
    if scan_date is None:
        scan_date, entry_date = _trading_days_around(datetime.now(ET).date())
    else:
        scan_date = str(scan_date)
        entry_date = (datetime.fromisoformat(scan_date) + timedelta(days=1)).date().isoformat()
        while not closing(datetime.fromisoformat(entry_date).date()):
            entry_date = (datetime.fromisoformat(entry_date) + timedelta(days=1)).date().isoformat()
    config = current_config(symbols)
    book = LPPrBBook(book_path or STATE / "lp-prb-ledger.sqlite3", config=config)
    pinned = pinned_contracts()
    planned, superseded, errors, skipped = [], {}, [], []
    stamp_base = datetime.now(ET).isoformat(timespec="seconds")
    for k, symbol in enumerate(symbols):
        if symbol not in pinned:
            skipped.append(symbol)
            continue
        try:
            candidates = canonical_signals(symbol, scan_date)
        except Exception as exc:  # one bad symbol must not kill the nightly batch
            errors.append({"symbol": symbol,
                           "error": type(exc).__name__ + ": " + str(exc)[:120]})
            continue
        # Freshness anchor: the frame's last bar (signal entry_day) must BE the
        # scan date — a stale bar cache would otherwise plan entries off setups
        # whose entry session already passed. signal_date (signal-bar date) is
        # audit info only and may trail scan_date when a symbol has cache gaps.
        fresh = [c for c in candidates if c.get("entry_day") == scan_date]
        if not fresh:
            continue
        fresh.sort(key=lambda c: -c["score"])  # one attempt per symbol per day: best score wins
        best, rest = fresh[0], fresh[1:]
        added = book.plan_insert(
            entry_day=entry_date, symbol=symbol, stamp=f"{stamp_base}-{symbol}",
            data={"strategy": best["strategy"], "signal_date": best["signal_date"],
                  "scan_date": scan_date, "level_c": best["level_c"], "stop_c": best["stop_c"],
                  "score": best["score"],
                  "superseded": [r["strategy"] for r in rest]},
        )
        if added:
            planned.append({"symbol": symbol, "strategy": best["strategy"],
                            "score": best["score"], "stop_c": best["stop_c"]})
        else:
            superseded[symbol] = "already planned"
        if k % 50 == 0:
            print(f"  scan {k}/{len(symbols)}", flush=True)
    summary = {
        "schema": SCAN_SCHEMA, "at": stamp_base, "scan_date": scan_date,
        "entry_date": entry_date, "config": config,
        "config_fingerprint": config_fingerprint(config),
        "symbols_scanned": len(symbols) - len(skipped),
        "symbols_skipped_unpinned": len(skipped),
        "planned": len(planned), "planned_rows": planned,
        "superseded": superseded, "errors": errors,
    }
    publish(STATE / "lp-prb-scan.json", summary)
    return summary


# --------------------------------------------------------------------------
# Sizing — research conventions via the engine formulas, rr pinned at 2.0.
# --------------------------------------------------------------------------


def size_plan(symbol: str, stop_c: int, open_c: int, day: dict,
              capital: int = SLEEVE_CENTS):
    """Plan the bracket at the observed open, or None with a reason."""
    if open_c <= stop_c:
        return None, "opening_gap_through_stop"
    plan = size(symbol, open_c, stop_c, day["remaining"], day["cash"], rr=RR, capital=capital)
    if plan is None:
        return None, "size_zero"
    return plan, None


# --------------------------------------------------------------------------
# Pure state transitions — broker I/O lives in the worker; tests drive this.
# --------------------------------------------------------------------------


def _exit_ids(item: dict) -> set:
    return {item["ids"][1], item["ids"][2]}


def decide_item_state(item: dict, obs: dict, now: datetime, halted: bool) -> tuple[str, dict]:
    """(action, fields) for one reservation.

    Actions: hold · mark_holding · close · void · cancel_then_void · drain_exit
    obs keys: bought, sold, held, legs_working (set of working exit ids),
    net (cents or None until commissions settle), deadline (bool).
    """
    state = item["state"]
    if state in CLOSED_STATES:
        return "hold", {}
    if halted:
        if obs["held"] > 0:
            return "drain_exit", {}
        if obs["bought"] > 0 and obs["bought"] == obs["sold"]:
            if obs.get("net") is not None:
                # Already flat with settled commissions: record the realized
                # trade — a halt must never erase closed evidence.
                return "close", {"pnl": obs["net"]}
            return "hold", {}  # awaiting commissions; voiding would erase the trade
        if state in ("RESERVED", "WORKING", "DRAIN", "EXITING"):
            return "cancel_then_void", {}
        return "hold", {}
    if state == "PLANNED":
        return "hold", {}
    bought, sold, held = obs["bought"], obs["sold"], obs["held"]
    qty = item["qty"]
    if state in ("RESERVED", "WORKING"):
        if bought == 0 and sold == 0:
            if obs["deadline"]:
                return "cancel_then_void", {}
            return "hold", {}
        if bought == qty and held == qty:
            if obs["legs_working"] >= _exit_ids(item):
                return "mark_holding", {}
            if obs["legs_working"]:
                return "hold", {}  # partially protected; reconcile next cycle
            return "drain_exit", {}  # protection lost with a full fill: never leave it bare
        if bought > 0 and obs["deadline"]:
            return "drain_exit", {}  # partial fill at the deadline: cancel rest, exit filled
        return "hold", {}
    if state == "HOLDING":
        if bought == qty and sold == 0:
            if obs["legs_working"] >= _exit_ids(item):
                return "hold", {}
            return "drain_exit", {}  # GTC legs vanished overnight: restore protection via exit
        if sold >= bought and bought == qty:
            if obs.get("net") is None:
                return "hold", {}  # awaiting commissions; retries are safe, closing is not
            return "close", {"pnl": obs["net"]}
        return "hold", {}
    if state in ("DRAIN", "EXITING"):
        if obs["held"] == 0 and obs["bought"] == obs["sold"]:
            if obs.get("net") is None:
                return "hold", {}
            return "close", {"pnl": obs["net"]}
        return "hold", {}
    return "hold", {}


# --------------------------------------------------------------------------
# Worker — inherits the shared-account safety machinery from Paper.
# --------------------------------------------------------------------------


class LPPrBWorker(Paper):
    """Multi-day LP/PRB book on one dedicated Paper client.

    Differences from the ORB Paper worker: multiple concurrent reservations,
    GTC bracket legs, entry deadline instead of flatten deadline, dedicated
    client-id namespace, close evidence records held positions instead of
    requiring flat.
    """

    _reconciled = False

    def session_executions(self, active=None):
        """All my fills (dedicated client), matched against the ledger.

        The dedicated client id makes ownership unambiguous; a PL ref the
        ledger does not know is tampering or a crash leftover and blocks.
        """
        known = {r["ref"]: r for r in self.book.rows()}
        executions, seen = [], set()
        for fill in self.ib.reqExecutions():
            e = fill.execution
            if e.clientId != self.cid:
                continue
            row = known.get(e.orderRef)
            require(
                row is not None
                and e.orderRef.startswith(REF_PREFIX)
                and e.acctNumber == self.account
                and fill.contract.conId == row["con_id"]
                and (e.orderId in row["ids"]
                     or (row.get("exit_id") is not None and e.orderId == row["exit_id"]))
                and e.side == ("BOT" if e.orderId == row["ids"][0] else "SLD"),
                "Unowned executions: inspect TWS",
            )
            prefix, dot, suffix = e.execId.rpartition(".")
            key = prefix if dot and suffix.isdecimal() else e.execId
            require(key and key not in seen, "Duplicate or corrected execution: inspect TWS")
            seen.add(key)
            executions.append(fill)
        return executions

    def execution_totals(self, item, executions):
        """Like Paper.execution_totals but multi-day: entry_day .. session."""
        from decimal import Decimal

        quantities = dict.fromkeys(item["ids"], 0)
        if item.get("exit_id") is not None:
            require(item["exit_id"] not in quantities, "Duplicate exit ID")
            quantities[item["exit_id"]] = 0
        reports = {f.execution.execId: f.commissionReport for f in self.ib.fills()}
        bought = sold = 0
        amount = Decimal(0)
        fees_ready = True
        seen = set()
        lo = item.get("entry_day") or item["day"]
        for f in executions:
            e = f.execution
            if e.orderRef != item["ref"]:
                continue
            buy = e.orderId == item["ids"][0]
            day = e.time.astimezone(ET).date().isoformat()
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
                and lo <= day <= str(self.session),
                "Execution conflict",
            )
            seen.add(e.execId)
            qty = int(e.shares)
            quantities[e.orderId] += qty
            bought += qty if buy else 0
            sold += 0 if buy else qty
            amount += Decimal(str(e.price)) * (-qty if buy else qty)
            fee = reports.get(e.execId)
            if (not fee or fee.execId != e.execId or fee.currency != "USD"
                    or not abs(fee.commission) < 1e6):
                fees_ready = False
            else:
                amount -= Decimal(str(fee.commission))
        return quantities, bought, sold, cents(amount) if fees_ready else None

    def safe_to_trade(self):
        """Shared-account preflight that tolerates MY held positions.

        Foreign PD orders (ORB worker namespace) or PL orders the ledger does
        not know block. My own reservations are expected.
        """
        self.check()
        known = {r["ref"] for r in self.book.rows()}
        mine = [t for t in self.ib.reqAllOpenOrders()
                if t.order.orderRef.startswith(("PD", REF_PREFIX))]
        foreign = [t for t in mine
                   if t.order.orderRef.startswith("PD") or t.order.orderRef not in known]
        require(not foreign, "Foreign or unknown working orders remain: inspect TWS")

    def observe(self, item):
        working, bought, held, net = self.snapshot(item)
        sold = bought - held
        legs = {oid for oid in working if oid != item["ids"][0]}
        return dict(bought=bought, sold=sold, held=held, legs_working=legs, net=net,
                    deadline=self.clock().time() >= ENTRY_DEADLINE, working=working)

    def submit(self, item: dict, plan: Plan, open_c: int, now: datetime):
        require(not self.halted(), "Halted")
        self.safe_to_trade()
        contract = self.contract(item["symbol"])
        require(
            not any(p.position and p.contract.conId == contract.conId
                    for p in self.ib.reqPositions()),
            "Pre-existing position on traded contract",
        )
        lmt = open_c + SLIP  # marketable by the slip reserve already in sizing
        funds = [float(v.value) for v in self.ib.accountSummary()
                 if v.account == self.account and v.tag == "AvailableFunds"
                 and v.currency == "USD"]
        require(len(funds) == 1 and math.isfinite(funds[0])
                and cents(funds[0]) >= lmt * plan.qty + FEES,
                "Insufficient or unverified USD funds")
        stamp, bid, ask = self.quote(contract)
        self.safe_to_trade()
        legs = self._legs(contract, plan, lmt)
        ids = self._classify_legs(legs)
        now2 = self.clock()
        require(slot_ok(now2) and quote_fresh(now2, stamp, bid, ask), "Stale or unsafe quote")
        require(not self.halted(), "Halted")
        reserved = self.book.reserve(now2, item, plan, contract.conId, ids, lmt)
        for order in legs:
            order.orderRef = reserved["ref"]
            require(self.ib.isConnected() and not self.halted(),
                    "Interrupted bracket: reconcile")
            self.ib.placeOrder(contract, order)
        self.book.change(reserved, "WORKING")
        return reserved

    def _legs(self, contract, plan: Plan, lmt: int):
        parent, a, b = self.ib.bracketOrder(
            "BUY", plan.qty, lmt / 100, plan.target / 100, plan.stop / 100,
            account=self.account, tif="DAY", outsideRth=False,
        )
        # Bracket exits persist overnight: GTC legs, RTH-only execution.
        # Identify by order type, never by library return order.
        sells = [o for o in (a, b) if o.action == "SELL"]
        require(len(sells) == 2, "Unexpected bracket legs")
        for o in sells:
            o.tif = "GTC"
        return [parent, *sells]

    @staticmethod
    def _classify_legs(legs):
        parent = legs[0]
        target = next(o for o in legs[1:] if o.orderType == "LMT")
        stop = next(o for o in legs[1:] if o.orderType == "STP")
        return [parent.orderId, target.orderId, stop.orderId]

    def manage(self) -> str:
        self.check()
        statuses = []
        for item in self.book.actives():
            if item["state"] == "PLANNED":
                continue
            statuses.append(self._manage_item(item))
        return statuses[0] if statuses else "No active reservations"

    def _manage_item(self, item):
        now = self.clock()
        obs = self.observe(item)
        action, fields = decide_item_state(item, obs, now, self.halted())
        if action == "hold":
            return "Protected" if item["state"] == "HOLDING" else "Working"
        if action == "mark_holding":
            self.book.change(item, "HOLDING", filled=obs["bought"])
            return "Holding overnight"
        if action == "close":
            exit_kind = self._exit_kind(item)
            self.book.finish(item, fields["pnl"], filled=obs["bought"],
                             closed_at=now.isoformat(), exit=exit_kind)
            return f"Closed ({exit_kind})"
        if action == "void":
            self.book.change(item, "VOID")
            return "Void"
        if action == "cancel_then_void":
            self._cancel_legs(item, obs["working"])
            item = self._reload(item)
            if item["state"] in ("RESERVED", "WORKING", "DRAIN"):
                self.book.change(item, "VOID")
            return "Cancelled (unfilled)"
        if action == "drain_exit":
            return self._drain_exit(item, obs)
        return "Working"

    def _drain_exit(self, item, obs):
        now = self.clock()
        if item["state"] not in ("DRAIN", "EXITING"):
            self.book.change(item, "DRAIN")
            item = self._reload(item)
        self._cancel_legs(item, obs["working"])
        item = self._reload(item)
        held = obs["held"]
        if held <= 0:
            if item["state"] == "EXITING" and obs["bought"] == obs["sold"]:
                require(obs["net"] is not None, "Awaiting commissions")
                self.book.finish(item, obs["net"], filled=obs["bought"],
                                 closed=now.isoformat(), exit="EXIT")
                return "Closed (EXIT)"
            if obs["bought"] == 0:
                self.book.change(item, "VOID")
                return "Cancelled (unfilled)"
            return "Cancelling"
        # Market-exit the held shares exactly like the ORB worker's residual exit.
        contract = self.contract(item["symbol"], item["con_id"])
        self.check()
        current, _, quantity, _ = self.snapshot(item)
        require(not current and quantity == held and self.clock().date() <= self.session,
                "Exit state changed")
        from ib_insync import MarketOrder

        exit_order = MarketOrder(
            "SELL", held, account=self.account, orderRef=item["ref"],
            orderId=self.ib.client.getReqId(), tif="DAY", outsideRth=False,
        )
        require(exit_order.orderId > 0 and exit_order.orderId not in item["ids"],
                "Invalid exit ID")
        self.book.change(item, "EXITING", exit_id=exit_order.orderId, exit_qty=held)
        self.ib.placeOrder(contract, exit_order)
        return "Exit pending"

    def _cancel_legs(self, item, working):
        for oid, trade in working.items():
            if trade.orderStatus.status != "PendingCancel":
                self.ib.cancelOrder(trade.order)

    def _reload(self, item):
        for r in self.book.rows():
            if r["ref"] == item["ref"]:
                return r
        return item

    def _exit_kind(self, item):
        # Which leg carried the sell: target LMT, stop STP, or manual exit.
        fresh = self._reload(item)
        if fresh.get("exit_id") is not None:
            return "EXIT"
        sold_via_target = any(
            f.execution.orderId == fresh["ids"][1]
            for f in self.session_executions()
            if f.execution.orderRef == fresh["ref"]
        )
        return "TARGET" if sold_via_target else "STOP"

    def reconcile_open(self):
        """Session start: my held positions must match the ledger exactly."""
        self.safe_to_trade()
        positions = {p.contract.conId: p.position for p in self.ib.reqPositions() if p.position}
        held_count = 0
        for item in self.book.actives():
            if item["state"] not in ("HOLDING", "DRAIN", "EXITING"):
                continue
            held = item.get("filled", 0)
            require(positions.get(item["con_id"], 0) == held,
                    f"Position mismatch on {item['symbol']}: inspect TWS")
            if held > 0:
                held_count += 1
                if item["state"] == "HOLDING":
                    working = {t.order.orderId for t in self.ib.reqAllOpenOrders()
                               if t.order.orderRef == item["ref"]}
                    require(bool(working & _exit_ids(item)),
                            f"Overnight protection missing on {item['symbol']}: inspect TWS")
        return held_count

    def reconcile_day(self):
        """Close of session: evidence with held positions (never requires flat)."""
        self.check()
        # Protection loss at the close is drained before evidence is written.
        for item in list(self.book.actives()):
            if item["state"] in ("HOLDING", "DRAIN", "EXITING") and item.get("filled", 0) > 0:
                obs = self.observe(item)
                if not (obs["legs_working"] & _exit_ids(item)) and obs["held"] > 0:
                    self._drain_exit(item, obs)
        day = self.book.day(self.clock())
        evidence = {
            "schema": CLOSE_SCHEMA,
            "at": self.clock().isoformat(),
            "session": str(self.session),
            "coverage": {"reconciled": True},
            "planned_today": day["planned_today"],
            "attempts_today": day["attempts"],
            "closed_today": [
                {"ref": r["ref"], "symbol": r["symbol"], "strategy": r.get("strategy"),
                 "pnl_usd": round(r["pnl"] / 100, 2), "exit": r.get("exit"),
                 "hold_days": (datetime.fromisoformat(r["closed_at"]).date()
                               - datetime.fromisoformat(r["stamp"]).date()).days
                 if r.get("closed_at") and r.get("stamp") else None}
                for r in day["rows"] if r["state"] == "CLOSED"
            ],
            "open_positions": [
                {"symbol": r["symbol"], "strategy": r.get("strategy"),
                 "qty": r.get("filled"), "entry_c": r["entry"], "stop_c": r["stop"],
                 "target_c": r["target"], "state": r["state"]}
                for r in self.book.actives() if r.get("filled", 0) > 0
            ],
            "budget": {
                "daily_usd": self.book.capital * 5 // 100 / 100,
                "remaining_usd": round(day["remaining"] / 100, 2),
                "net_today_usd": round(day["net_today"] / 100, 2),
            },
        }
        publish(STATE / "close-evidence-lp-prb" / f"{self.session}.json", evidence)
        return evidence

    def cycle(self, book, cache):
        """One management pass; returns the dashboard payload."""
        now = self.clock()
        if not self.halted():
            self._entry_phase(book, now, cache)
        status = self.manage() if book.actives() else "Flat"
        if self.halted():
            status = "Halted"
        day = book.day(now)
        report = dict(
            schema=WORKER_SCHEMA, at=now.isoformat(), session=str(self.session),
            status=status, halted=self.halted(),
            day={k: v for k, v in day.items() if k != "rows"},
            rows=[{k: r.get(k) for k in ("ref", "symbol", "strategy", "state", "pnl",
                                         "entry", "stop", "target", "filled", "exit")}
                  for r in day["rows"]],
            open_positions=[
                {"symbol": r["symbol"], "strategy": r.get("strategy"), "qty": r.get("filled"),
                 "entry_c": r.get("entry"), "stop_c": r.get("stop"), "target_c": r.get("target"),
                 "state": r["state"]}
                for r in book.actives() if r.get("filled", 0) > 0
            ],
            scorecard=book.scorecard(now),
            errors=cache.get("errors", []),
        )
        cache["errors"] = []
        return report

    def _entry_phase(self, book, now, cache):
        today = str(now.date())
        planned = [r for r in book.rows() if r["state"] == "PLANNED" and r["day"] == today]
        if now.time() >= ENTRY_DEADLINE:
            for item in planned:
                book.change(item, "SKIPPED", reason="entry window closed")
            return
        if now.time() < ENTRY_OPEN:
            return
        for item in planned:
            try:
                self._try_enter(book, item, now, cache)
            except Blocked as exc:
                cache.setdefault("errors", []).append(
                    {"symbol": item["symbol"], "blocked": str(exc)})
            except Exception as exc:
                cache.setdefault("errors", []).append(
                    {"symbol": item["symbol"],
                     "error": type(exc).__name__ + ": " + str(exc)[:120]})

    def _try_enter(self, book, item, now, cache):
        symbol = item["symbol"]
        contract = self.contract(symbol)
        bars = self.ib.reqHistoricalData(
            contract, endDateTime=now, durationStr="1 D", barSizeSetting="1 min",
            whatToShow="TRADES", useRTH=True, formatDate=2, timeout=5,
        )
        today_bars = [b for b in bars
                      if b.date.astimezone(ET).date().isoformat() == str(now.date())]
        if not today_bars:
            cache.setdefault("errors", []).append(
                {"symbol": symbol, "error": "no opening bar yet"})
            return
        open_c = cents(today_bars[0].open)
        if open_c <= item["stop_c"]:
            book.change(item, "SKIPPED", reason="opening_gap_through_stop", open_c=open_c)
            return
        plan, reason = size_plan(symbol, item["stop_c"], open_c, book.day(now))
        if plan is None:
            book.change(item, "SKIPPED", reason=reason, open_c=open_c)
            return
        self.submit(item, plan, open_c, now)


# --------------------------------------------------------------------------
# Small pure helpers (module-level so tests drive them directly).
# --------------------------------------------------------------------------


def slot_ok(now: datetime) -> bool:
    return now.utcoffset() is not None


def quote_fresh(now: datetime, stamp: datetime, bid: float, ask: float) -> bool:
    return 0 <= (now - stamp).total_seconds() <= 3 and 0 < bid <= ask


def sold_of(item, bought, held):
    return bought - held


# --------------------------------------------------------------------------
# Session loop — date-scoped authorization, same shape as the ORB runner.
# --------------------------------------------------------------------------


def run_session(session: str, *, capital: int = SLEEVE_CENTS):
    now = datetime.now(ET)
    end = closing(now.date())
    require(session == str(now.date()) and end and now < end,
            "No matching open or upcoming session")
    STATE.mkdir(parents=True, exist_ok=True)
    lock = sqlite3.connect(STATE / "worker-lp-prb.lock", timeout=0)
    lock.execute("BEGIN EXCLUSIVE")
    try:
        book = LPPrBBook(STATE / "lp-prb-ledger.sqlite3", capital=capital)
        book.pin(current_config())
    except Exception:
        lock.close()
        raise
    worker, cache = None, {}
    try:
        while datetime.now(ET) < end:
            try:
                if not worker or not worker.ib.isConnected():
                    if worker:
                        worker.client.disconnect()
                    worker = connect(book, session, factory=LPPrBWorker,
                                     client_id_env="PAPER_DESK_LP_PRB_CLIENT_ID",
                                     default_cid=124)
                    if not worker._reconciled:
                        worker.reconcile_open()
                        worker._reconciled = True
                report = worker.cycle(book, cache)
            except Exception as exc:
                reason = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
                print("BLOCKED:", reason, flush=True)
                if worker is None:
                    raise Blocked(reason) from None
                report = dict(schema=WORKER_SCHEMA, at=datetime.now(ET).isoformat(),
                              session=session, status="Blocked: " + reason,
                              halted=worker.halted(), day={}, rows=[],
                              open_positions=[], scorecard={}, errors=[reason])
            try:
                publish(STATE / "lp-prb.json", report)
            except OSError:
                print("Monitor write failed; continuing position management", flush=True)
            if worker and worker.halted() and not book.actives():
                break
            if worker:
                worker.ib.sleep(15 if book.actives() else 30)
        status = "Stopped"
        if worker:
            try:
                worker.reconcile_day()
                status = "Close evidence recorded · held positions protected (GTC)"
            except Exception as exc:
                status = "Unresolved close: " + (
                    str(exc) if isinstance(exc, Blocked) else type(exc).__name__)
                print(status, flush=True)
            publish(STATE / "lp-prb.json",
                    dict(schema=WORKER_SCHEMA, at=datetime.now(ET).isoformat(),
                         session=session, status=status, halted=worker.halted(),
                         day={}, rows=[], open_positions=[], scorecard={}, errors=[]))
    finally:
        if worker:
            worker.client.disconnect()
        book.db.close()
        lock.close()