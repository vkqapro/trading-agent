"""One durable risk book. Never infer a fill from an acknowledgement or a missing order."""

import json
import sqlite3
from dataclasses import asdict

from .engine import CAPITAL, FEES, MAX_ATTEMPTS, SLEEVE_DOLLARS, budget, entry_window, slot
from .market import WATCH
from .replay import score


class Blocked(RuntimeError):
    """An operator-safe reason, never raw broker text."""


def require(ok, reason):
    if not ok:
        raise Blocked(reason)


class Book:
    def __init__(self, path, *, capital=CAPITAL):
        require(type(capital) is int and capital in {n * 100 for n in SLEEVE_DOLLARS}, "Unsupported sleeve capital")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS orders(
            ref TEXT PRIMARY KEY, day TEXT NOT NULL, symbol TEXT NOT NULL,
            stamp TEXT NOT NULL UNIQUE, data TEXT NOT NULL, state TEXT NOT NULL,
            pnl INTEGER, UNIQUE(day,symbol))""")
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute("CREATE TABLE IF NOT EXISTS sleeve (id INTEGER PRIMARY KEY CHECK (id = 1), capital INTEGER NOT NULL)")
                prior = self.db.execute("SELECT capital FROM sleeve WHERE id=1").fetchone()
                if prior is None:
                    legacy = self.db.execute("SELECT 1 FROM orders LIMIT 1").fetchone()
                    require(not legacy or capital == CAPITAL, "Existing legacy ledger uses the $10,000 sleeve")
                    self.db.execute("INSERT INTO sleeve VALUES (1, ?)", (capital,))
                else:
                    require(prior[0] == capital, "Sleeve differs from persisted ledger; do not reset the ledger")
        except Exception:
            self.db.close()
            raise
        self.capital = capital

    def active(self):
        rows = self.db.execute("SELECT data FROM orders WHERE state NOT IN ('CLOSED','VOID')").fetchall()
        require(len(rows) <= 1, "Conflicting reservations")
        return json.loads(rows[0][0]) if rows else None

    def day(self, now):
        records = [
            dict(json.loads(data), state=state, pnl=pnl)
            for data, state, pnl in self.db.execute(
                "SELECT data,state,pnl FROM orders WHERE day=? ORDER BY stamp", (str(now.date()),)
            )
        ]
        closed = [r for r in records if r["state"] == "CLOSED"]
        held = sum(r["risk"] for r in records if r["state"] not in ("CLOSED", "VOID"))
        return dict(
            rows=records,
            held=held,
            remaining=budget([r["pnl"] for r in closed], held, capital=self.capital),
            capital=self.capital,
            **score(closed, not held),
        )

    def reserve(self, now, p, con_id, ids):
        at = slot(now)
        require(entry_window(at) and 0 <= (now - at).total_seconds() < 90, "Entry window expired")
        require(
            p.symbol in WATCH and con_id > 0 and len(set(ids)) == len(ids) == 3 and min(ids) > 0,
            "Invalid instrument or order IDs",
        )
        require(
            all(type(x) is int for x in (p.qty, p.stop, p.entry, p.target))
            and p.qty > 0
            and 0 < p.stop < p.entry
            and 2 * (p.target - p.entry) >= 5 * (p.entry - p.stop),
            "Invalid bracket",
        )
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            require(not self.active(), "Unresolved reservation")
            day = self.day(at)
            # Only the daily loss budget resets overnight; the strategy's cash does not.
            realized, missing = self.db.execute(
                "SELECT COALESCE(SUM(pnl),0), COUNT(*)-COUNT(pnl) FROM orders WHERE state='CLOSED'"
            ).fetchone()
            require(not missing, "Closed reservation missing realized P&L")
            cash = self.capital + min(0, realized, day["net"])
            require(
                len(day["rows"]) < MAX_ATTEMPTS
                and p.risk <= min(self.capital // 200, day["remaining"])
                and p.entry * p.qty + FEES <= cash,
                "Risk limit",
            )
            ref = f"PD{at:%Y%m%d%H%M}-{p.symbol}"
            data = dict(
                **asdict(p),
                risk=p.risk,
                ref=ref,
                con_id=con_id,
                ids=ids,
                stamp=at.isoformat(),
                exit_id=None,
                state="RESERVED",
            )
            try:
                self.db.execute(
                    "INSERT INTO orders VALUES (?,?,?,?,?,?,NULL)",
                    (ref, str(at.date()), p.symbol, data["stamp"], json.dumps(data), "RESERVED"),
                )
            except sqlite3.IntegrityError as exc:
                raise Blocked("Duplicate decision") from exc
        return data

    def change(self, item, state, pnl=None, **fields):
        new = dict(item, state=state, **fields)
        with self.db:
            result = self.db.execute(
                "UPDATE orders SET data=?,state=?,pnl=? WHERE ref=? AND state=?",
                (json.dumps(new), state, pnl, item["ref"], item["state"]),
            )
            require(result.rowcount == 1, "Concurrent transition")
        return new

    def finish(self, item, pnl, **fields):
        self.change(item, "CLOSED", pnl, **fields)
