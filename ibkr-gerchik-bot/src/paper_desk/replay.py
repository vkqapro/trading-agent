"""Chronological portfolio replay; no TWS import. Reject ambiguous exit-bar ordering in favor of stops."""

from dataclasses import asdict
from datetime import datetime

from .engine import ET, FEES, FLATTEN, SLIP, STEP, closing, scan
from .market import STATE, publish, read_days, universe


def score(trades, complete=True):
    n = len(trades)
    wins = sum(t["pnl"] > 0 for t in trades)
    net = sum(t["pnl"] for t in trades) if complete else None
    return dict(
        count=n,
        wins=wins,
        net=net,
        rate=round(100 * wins / n, 2) if n else None,
        passed=(wins * 5 >= n * 3 and net > 0) if net is not None and n else None,
    )


def settle(active, entered, b, end):
    """Shared one-bar limit and adverse-first bracket simulation, on a validated closed bar."""
    at = b.at
    if at == entered and (b.low >= active.entry or b.open <= active.stop):
        return "Expired", None
    if at >= end - FLATTEN:
        reason, price = "TIME", b.open - SLIP
    elif b.low <= active.stop:
        reason, price = "STOP", min(active.stop, b.open) - SLIP
    elif b.high > active.target and (at != entered or b.open <= active.entry):
        reason, price = "TARGET", active.target
    else:
        return "Open", None
    return reason, dict(
        **asdict(active),
        start=entered.strftime("%H:%M"),
        end=at.strftime("%H:%M"),
        exit=price,
        reason=reason,
        pnl=(price - active.entry) * active.qty - FEES,
    )


def replay_day(series, day, *, scanner=scan):
    end = closing(day)
    start = end.replace(hour=9, minute=30)
    trades, used = [], set()
    active = None
    complete = True
    for i in range(7, (end - FLATTEN - start) // STEP + 1):
        at = start + i * STEP
        if not active:
            # A missing candle can shift later bars into a naive positional slice.
            history = {s: [b for b in rows[:i] if b.at < at] for s, rows in series.items()}
            picks = scanner(history, at, [t["pnl"] for t in trades], used)
            if not picks:
                continue
            active = picks[0]
            used.add(active.symbol)
            entered = at
        rows = series[active.symbol]
        if (
            i >= len(rows)
            or rows[i].at != at
            or rows[i].volume <= 0
            or not 0
            < rows[i].low
            <= min(rows[i].open, rows[i].close)
            <= max(rows[i].open, rows[i].close)
            <= rows[i].high
        ):
            complete = False
            break
        action, trade = settle(active, entered, rows[i], end)
        if trade:
            trades.append(trade)
        if action != "Open":
            active = None
    return dict(
        date=str(day), symbols=len(series), attempts=len(used), trades=trades, **score(trades, complete)
    )


def summary(days):
    traded = [d for d in days if d["passed"] is not None]
    trades = [t for d in traded for t in d["trades"]]
    stats = score(trades)
    del stats["passed"]  # An aggregate rate is never evidence of daily success.
    return dict(
        **stats,
        sessions=len(days),
        traded=len(traded),
        green=sum(d["net"] > 0 for d in traded),
        success=sum(d["passed"] for d in traded),
        incomplete=sum(d["net"] is None for d in days),
        worst=min((d["net"] for d in traded), default=None),
    )


def replay():
    now = datetime.now(ET)
    symbols = universe()
    data, errors = read_days(symbols)
    days = [replay_day(data[d], d) for d in sorted(data) if closing(d) <= now]
    if not days:
        raise RuntimeError("No closed sessions in the IBKR five-minute cache")
    report = dict(
        generated=now.isoformat(),
        symbols=symbols,
        errors=errors,
        days=days,
        summary=summary(days),
        recent=summary(days[-20:]),
    )
    publish(STATE / "replay.json", report)
    return report
