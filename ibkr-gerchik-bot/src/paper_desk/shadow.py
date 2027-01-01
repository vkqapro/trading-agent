"""Forward-only observation of the local five-minute cache. No broker dependency."""

from contextlib import closing as close_db
from dataclasses import asdict
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

from .engine import ET, STEP, FLATTEN, Plan, budget, closing, contiguous, entry_window, slot
from .market import BARS, STATE, publish, read_days, universe
from .replay import score, settle, summary
from .walk_forward import MIN_BASKET, strength


def fingerprint():
    digest = sha256()
    for name in ("engine", "market", "replay", "walk_forward", "shadow"):
        source = Path(__file__).with_name(name + ".py").read_text(encoding="utf-8")
        digest.update(source.encode("utf-8"))
    return digest.hexdigest()


VERSION = fingerprint()


def window(now):
    at = slot(now)
    end = closing(at.date())
    return bool(
        end
        and end.replace(hour=10, minute=5) <= at <= end - FLATTEN + STEP
        and 60 <= (now - at).total_seconds() < 90
    )


def encode(series):
    return {
        s: [[b.at.isoformat(), b.open, b.high, b.low, b.close, b.volume] for b in bars]
        for s, bars in series.items()
    }


def advance(previous, prior_inputs, data, now, names):
    at = slot(now)
    end = closing(at.date())
    start = end.replace(hour=10, minute=5)
    final = at == end - FLATTEN + STEP
    day: dict = previous or dict(
        basket=[], used=[], active=None, entered=None, trades=[], incomplete=None
    )
    members = day["basket"] if previous else names
    rows = {s: [b for b in data.get(s, []) if b.at + STEP <= at] for s in members}
    current = {s: v for s, v in rows.items() if contiguous(v, at)}
    evidence = encode(current)
    if not previous:
        day["basket"] = sorted(current)
    expected = datetime.fromisoformat(previous["slot"]) + STEP if previous else start
    problem = day["incomplete"]
    if not problem and at != expected:
        problem = f"Missed {expected:%H:%M} ET"
    if not problem and len(current) < MIN_BASKET:
        problem = "Insufficient fresh history"
    if not problem and day["active"] and day["active"]["symbol"] not in current:
        problem = "Missing position bar"
    if not problem and any(
        evidence[s][: len(old)] != old for s, old in prior_inputs.items() if s in evidence
    ):
        problem = "History revised"
    action = "No signal"
    if problem:
        action = "Incomplete"
    elif day["active"]:
        plan = Plan(**day["active"])
        entered = datetime.fromisoformat(day["entered"])
        bar = current[plan.symbol][-1]
        action = "Pending"
        if bar.at >= entered:
            action, trade = settle(plan, entered, bar, end)
            if trade:
                day["trades"].append(trade)
            if action != "Open":
                day.update(active=None, entered=None)
    elif entry_window(at) and entry_window(at + STEP):
        picks = strength(current, at, [t["pnl"] for t in day["trades"]], set(day["used"]))
        if picks:
            # The slot's opening print predates observation. Only the next full bar can fill.
            plan = picks[0]
            day.update(active=asdict(plan), entered=(at + STEP).isoformat())
            day["used"].append(plan.symbol)
            action = "Signal"
    else:
        action = "Entries closed"
    held = Plan(**day["active"]).risk if day["active"] else 0
    day.update(
        date=str(at.date()),
        slot=at.isoformat(),
        observed=now.isoformat(),
        action=action,
        symbols=len(current),
        missing=sorted(set(members) - current.keys()),
        final=final,
        attempts=len(day["used"]),
        incomplete=problem,
        held=held,
        remaining=budget([t["pnl"] for t in day["trades"]], held),
        **score(day["trades"], complete=final and not problem and not held),
    )
    # Retain the last seen prefix even for a name temporarily absent from a scan.
    return day, prior_inputs | evidence


def record(db, data, now, names, *, version=VERSION):
    """One committed decision per slot; same-slot retries always return the original evidence."""
    if not window(now):
        raise ValueError("Outside observation window")
    at = slot(now)
    db.parent.mkdir(parents=True, exist_ok=True)
    frozen = json.dumps([version, sorted(names)])
    with close_db(sqlite3.connect(db)) as con, con:
        con.execute("BEGIN IMMEDIATE")
        con.execute(
            "CREATE TABLE IF NOT EXISTS observations "
            "(slot TEXT PRIMARY KEY, day TEXT, frozen TEXT, result TEXT, inputs TEXT)"
        )
        row = con.execute(
            "SELECT slot, day, frozen, result, inputs FROM observations " "ORDER BY slot DESC LIMIT 1"
        ).fetchone()
        previous, inputs = None, {}
        if row:
            if row[2] != frozen:
                raise ValueError("Rules or universe differ from frozen experiment")
            if at.isoformat() < row[0]:
                raise ValueError("Cannot backdate observations")
            if at.isoformat() == row[0]:
                return json.loads(row[3])
            if row[1] == str(at.date()):
                previous, inputs = json.loads(row[3]), json.loads(row[4])
        result, evidence = advance(previous, inputs, data, now.astimezone(ET), names)
        con.execute(
            "INSERT INTO observations VALUES (?,?,?,?,?)",
            (at.isoformat(), str(at.date()), frozen, json.dumps(result), json.dumps(evidence)),
        )
        return result


def latest(db, *, version=VERSION):
    if not db.exists():
        return None, summary([])
    with close_db(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        frozen = con.execute("SELECT frozen FROM observations LIMIT 1").fetchone()
        if frozen and json.loads(frozen[0])[0] != version:
            raise ValueError("Source differs from frozen experiment")
        days = [
            json.loads(row[0])
            for row in con.execute(
                "SELECT result FROM observations WHERE slot IN "
                "(SELECT max(slot) FROM observations GROUP BY day) ORDER BY day"
            )
        ]
    return (days[-1] if days else None), summary(days)


def fresh_cache(names, at):
    # Reject a file caught mid-refresh and an in-progress candle written before its close.
    def stamp(s):
        try:
            return (BARS / f"{s}__intraday_5m.csv").stat().st_mtime_ns
        except OSError:
            return 0

    before = {s: stamp(s) for s in names}
    eligible = [s for s in names if before[s] >= int(at.timestamp()) * 1_000_000_000]
    days, errors = read_days(eligible, asof=at)
    return {
        s: rows
        for s, rows in days.get(at.date(), {}).items()
        if s not in errors and stamp(s) == before[s]
    }


def observe():
    db = STATE / "shadow-v1.sqlite3"
    now = datetime.now(ET)
    if window(now):
        names = universe()
        data = fresh_cache(names, slot(now))
        ready = datetime.now(ET)
        if slot(ready) == slot(now) and window(ready):
            record(db, data, ready, names)
    day, totals = latest(db)
    now = datetime.now(ET)
    end = closing(now.date())
    state = "Waiting for observation window" if end else "No scheduled session"
    if end and now >= end.replace(hour=10, minute=6, second=30):
        state = "No observations today"
    if day and day["date"] == str(now.date()):
        state = day["incomplete"] or day["action"]
        if day["final"] and not day["incomplete"]:
            state = "Session complete" if day["count"] else "No trades"
        elif not day["final"] and now >= datetime.fromisoformat(day["slot"]) + STEP + timedelta(
            seconds=90
        ):
            state = "Missed observation"
    status = dict(at=now.isoformat(), status=state, version=VERSION, day=day, summary=totals)
    publish(STATE / "shadow.json", status)
    return status


def run(watch):
    last = None
    while True:
        status = observe()
        marker = (status["status"], (status["day"] or {}).get("slot"))
        if marker != last:
            print(json.dumps(status), flush=True)
            last = marker
        if not watch:
            return
        time.sleep(15)
