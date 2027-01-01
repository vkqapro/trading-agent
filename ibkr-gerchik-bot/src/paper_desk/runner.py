"""Single authorized Eastern session. Reconcile before any new research/entry work."""

from dataclasses import asdict
from datetime import datetime, timedelta
import sqlite3

from .engine import CAPITAL, ET, MAX_ATTEMPTS, FEES, STEP, closing, entry_window, scan, slot
from .ledger import Book, Blocked, require
from .market import STATE, publish
from .session_evidence import close_window, record_close


def cycle(worker, cache):
    now = worker.clock()
    at = slot(now)
    book = worker.book
    if book.active():
        status = worker.manage()
        cache.clear()
        cache["last"] = at.isoformat()
    elif worker.halted():
        status = "Halted"
    elif not entry_window(at):
        status = "Outside entry window"
    elif cache.get("last") == at.isoformat():
        status = cache.get("status", "Waiting for next bar")
    elif (now - at).total_seconds() >= 75:
        status = "Waiting for next bar"
    else:
        day = book.day(now)
        cache.clear()
        cache["last"] = at.isoformat()
        if day["remaining"] <= FEES or len(day["rows"]) >= MAX_ATTEMPTS:
            status = "Risk or attempt limit"
        else:
            series, skipped = worker.load(at)
            picks = scan(
                series,
                at,
                [r["pnl"] for r in day["rows"] if r["state"] == "CLOSED"],
                {r["symbol"] for r in day["rows"]},
                capital=book.capital,
            )
            cache.update(scanned=len(series), skipped=skipped, candidates=[asdict(p) for p in picks])
            status = "No signal" if series else "No current bars"
            if picks:
                worker.submit(picks[0], at)
                status = "Submitted, awaiting confirmation"
    cache["status"] = status
    return dict(cache, day=book.day(now), at=worker.clock().isoformat())


def run(session, *, capital=CAPITAL):
    from .broker import connect

    now = datetime.now(ET)
    end = closing(now.date())
    require(session == str(now.date()) and end and now < end, "No matching open or upcoming session")
    STATE.mkdir(parents=True, exist_ok=True)
    lock = sqlite3.connect(STATE / "worker.lock", timeout=0)
    lock.execute("BEGIN EXCLUSIVE")
    try:
        book = Book(STATE / "orders.sqlite3", capital=capital)
    except Exception:
        lock.close()
        raise
    worker, cache = None, {}
    checked_slots = set()
    opening_slot = end.replace(hour=10, minute=5)
    had_failure = now > opening_slot
    try:
        while datetime.now(ET) < end:
            try:
                if not worker or not worker.ib.isConnected():
                    if worker:
                        worker.client.disconnect()
                    worker = connect(book, session)
                report = cycle(worker, cache)
                observed_at = slot(datetime.fromisoformat(report["at"]))
                if (entry_window(observed_at) and report.get("last") == observed_at.isoformat()
                        and report["status"] not in ("No current bars", "Waiting for next bar", "Halted")):
                    checked_slots.add(report["last"])
            except Exception as exc:
                had_failure = True
                reason = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
                print("BLOCKED:", reason, flush=True)
                cache["status"] = "Blocked: " + reason
                report = dict(cache, at=datetime.now(ET).isoformat(), day=book.day(datetime.now(ET)))
                if not worker:
                    publish(STATE / "worker.json", report)
                    raise Blocked(reason) from None
            try:
                publish(STATE / "worker.json", report)
            except OSError:
                print("Monitor write failed; continuing position management", flush=True)
                if not book.active():
                    raise
            if worker.halted() and not book.active():
                break
            worker.ib.sleep(2 if book.active() else 5)
        status = "Unresolved: inspect TWS" if book.active() else "Stopped"
        if worker and close_window(end, worker.clock()):
            try:
                last_entry = end - timedelta(hours=1)
                expected = {(opening_slot + n * STEP).isoformat()
                            for n in range((last_entry - opening_slot) // STEP)}
                record_close(STATE, end, worker.clock, worker.reconcile_close,
                             coverage_complete=not had_failure and expected <= checked_slots)
                status = "Flat at close snapshot · account P&L unscored"
            except Exception as exc:
                reason = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
                status = "Unresolved close: " + reason
                print(status, flush=True)
        publish(
            STATE / "worker.json",
            dict(at=datetime.now(ET).isoformat(), day=book.day(now), status=status),
        )
    finally:
        if worker:
            worker.client.disconnect()
        book.db.close()
        lock.close()
