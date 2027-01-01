"""Capacity-constrained daily-bar simulation for collected LP/PRB signals.

$5,000 sleeve. Mirrors src/paper_desk conventions exactly:
  * engine.py: DAILY = capital*5//100; per-trade cap = capital//200;
    FEES=200c flat per round trip; SLIP=2c/share; MAX_ATTEMPTS=10;
    budget = max(0, DAILY - sum(max(0,-pnl) closed today) - reserved_open_risk);
    cash = capital + min(0, sum(closed pnl)); size() qty formula; target =
    entry + ceil(rr*gap); Plan.risk = (gap + SLIP)*qty + FEES.
  * replay.py settle(): adverse-first (stop checked before target); stop exit
    min(stop, open) - SLIP (gap-through penalty); target exact fill; entry bar
    with open <= stop => no trade ("Opening gap"/"Expired" precedent).
  * minutes.py: entry rejected when the bar opens at/below the stop.

Documented sim-only conventions (beyond canonical detector):
  * Same-day resolution on the entry day: stop-first (conservative); target
    allowed same day when open <= entry (engine guard, always satisfied here
    because entry = max(planned, open)).
  * Gap-up fill (open > planned entry) charged +SLIP (market-like); limit fill
    at the planned entry charged no entry slip (fills.py limit semantics).
  * Carried positions reserve their risk against each day's budget until exit
    (shared-account safety extension; intraday engine has no carryover).
  * Candidates ordered by (score desc, symbol asc); one position per symbol;
    MAX_ATTEMPTS=10 entries/day.
  * Positions open at window end are force-closed at the last bar close - SLIP
    (flagged FORCED; counted as closed trades).
  * Windows run as independent accounts (fresh capital each).
"""
from __future__ import annotations

import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fast_signals import BARS, REPO, load_frame, resolve_bar_path  # noqa: E402

CAPITAL = 500_000          # $5,000 sleeve, integer cents
DAILY = CAPITAL * 5 // 100  # 25_000 = $250
FEES = 200                  # $2 flat per round trip (engine)
SLIP = 2                    # 2c/share (engine)
MAX_ATTEMPTS = 10
PER_TRADE = CAPITAL // 200  # 2_500 = $25

DISCOVERY = ("2000-01-01", "2026-06-30")
HOLDOUT = ("2026-07-01", "2026-12-31")
SCOPES = ("LP1", "LP2", "PRB1", "PRB2", "COMBINED")


def cents(x) -> int:
    return int(round(float(x) * 100))


def load_signals(path: Path):
    by_day = defaultdict(list)
    status_counts = defaultdict(int)
    n = 0
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            rec = json.loads(line)
            n += 1
            status_counts[rec.get("status")] += 1
            if rec.get("status") == "READY" and rec.get("side") == "LONG":
                by_day[rec["entry_day"]].append(rec)
    for day in by_day:
        by_day[day].sort(key=lambda r: (-(float(r.get("score") or 0.0)), r["ticker"]))
    return by_day, dict(status_counts), n


def load_bars(symbols):
    """{sym: {date: (o,h,l,c) cents}} + sorted union of dates."""
    bars = {}
    dates = set()
    for sym in symbols:
        path = resolve_bar_path(sym)
        if path is None:
            continue
        df = load_frame(path)
        m = {}
        for row in df.itertuples(index=False):
            m[str(row.date)] = (cents(row.open), cents(row.high), cents(row.low), cents(row.close))
        bars[sym] = m
        dates.update(m.keys())
    return bars, sorted(dates)


def run_account(cands, bars, dates, rr, nocap=False, window=("2000-01-01", "2026-12-31")):
    """One $5K account over the given candidate stream. Returns trade list."""
    lo, hi = window
    day_index = {d: i for i, d in enumerate(dates)}
    first_cand = min((d for d in dates if lo <= d <= hi and d in cands), default=None)
    if first_cand is None:
        return [], {"candidates": 0, "rejects": defaultdict(int)}
    # Walk EVERY trading day (exits resolve on days without new candidates).
    cand_days = [d for d in dates if lo <= d <= hi and d in cands]
    walk_days = [d for d in dates if first_cand <= d <= hi]
    positions = {}
    closed = []
    trades = []
    rejects = defaultdict(int)
    cur = [None]
    day_losses = 0
    closed_sum = 0

    def close_position(sym, pos, day, exit_px, reason):
        nonlocal day_losses, closed_sum
        pnl = (exit_px - pos["entry"]) * pos["qty"] - FEES
        trades.append({
            "symbol": sym, "strategy": pos["strategy"], "entry_day": pos["entry_day"],
            "exit_day": day, "entry": pos["entry"], "stop": pos["stop"],
            "target": pos["target"], "qty": pos["qty"], "exit": exit_px,
            "reason": reason, "pnl": pnl, "risk": pos["risk"],
            "r": pnl / pos["risk"], "hold_days": day_index.get(day, 0) - day_index[pos["entry_day"]],
            "score": pos["score"],
        })
        closed.append(pnl)
        closed_sum += pnl
        if day == cur[0]:
            day_losses += max(0, -pnl)

    for day in walk_days:
        cur[0] = day
        day_losses = 0  # engine budget resets each session (closed = today only)
        # ---- exit phase: positions entered on earlier days -------------------
        for sym in list(positions):
            pos = positions[sym]
            bar = bars.get(sym, {}).get(day)
            if bar is None:
                continue  # halted/missing: hold
            o, h, l, c = bar
            if o <= pos["stop"]:
                close_position(sym, pos, day, o - SLIP, "STOP_GAP")
                del positions[sym]
            elif l <= pos["stop"]:
                close_position(sym, pos, day, pos["stop"] - SLIP, "STOP")
                del positions[sym]
            elif h > pos["target"]:
                close_position(sym, pos, day, pos["target"], "TARGET")
                del positions[sym]

        # ---- entry phase ------------------------------------------------------
        entries = 0
        entered_today = set()
        for rec in cands.get(day, ()):
            if entries >= MAX_ATTEMPTS:
                rejects["max_attempts"] += 1
                continue
            sym = rec["ticker"]
            if sym in positions or sym in entered_today:
                rejects["dup_symbol"] += 1
                continue
            bar = bars.get(sym, {}).get(day)
            if bar is None:
                rejects["no_bar"] += 1
                continue
            o, h, l, c = bar
            planned_c = cents(rec["planned_entry_price"])
            eff_c = cents(rec["entry_price"])
            stop_c = cents(rec["stop_price"])
            entry_c = eff_c + SLIP if eff_c > planned_c else eff_c
            if o <= stop_c:
                rejects["open_gap"] += 1
                continue
            if not 0 < stop_c < entry_c:
                rejects["invalid_stop"] += 1
                continue
            gap = entry_c - stop_c
            # Engine recomputes budget()/cash per candidate (scan() loop).
            reserved = sum(p["risk"] for p in positions.values())
            available = 10**12 if nocap else max(0, DAILY - day_losses - reserved)
            cash = CAPITAL + min(0, closed_sum)
            if not nocap and available <= FEES:
                rejects["budget_exhausted"] += 1
                continue
            avail_size = min(PER_TRADE, available)
            qty = min((avail_size - FEES) // (gap + SLIP), (min(CAPITAL, cash) - FEES) // entry_c)
            if qty <= 0:
                rejects["size_zero"] += 1
                continue
            target_c = entry_c + math.ceil(rr * gap)
            risk_c = (gap + SLIP) * qty + FEES
            if not nocap and risk_c > available:
                rejects["budget"] += 1
                continue
            pos = {"symbol": sym, "strategy": rec["strategy"], "entry_day": day,
                   "entry": entry_c, "stop": stop_c, "target": target_c,
                   "qty": qty, "risk": risk_c, "score": rec.get("score")}
            # same-day resolution (adverse-first; engine settle() semantics)
            if l <= stop_c:
                close_position(sym, pos, day, stop_c - SLIP, "STOP_SAMEDAY")
                rejects["same_day_stop"] += 1
                entries += 1
                entered_today.add(sym)
                available -= risk_c
                continue
            if h > target_c and o <= entry_c:
                close_position(sym, pos, day, target_c, "TARGET_SAMEDAY")
                entries += 1
                entered_today.add(sym)
                available -= risk_c
                continue
            positions[sym] = pos
            entries += 1
            entered_today.add(sym)
            available -= risk_c

    # ---- force-close at window end -------------------------------------------
    for sym, pos in list(positions.items()):
        hist = [d for d in bars.get(sym, {}) if d <= hi]
        if not hist:
            continue
        last = max(hist)
        o, h, l, c = bars[sym][last]
        close_position(sym, pos, last, c - SLIP, "FORCED")
        del positions[sym]
    return trades, {"candidates": sum(len(cands.get(d, ())) for d in cand_days),
                    "rejects": dict(rejects)}


def months_span(trades, span_start, span_end):
    months = {t["exit_day"][:7] for t in trades}
    y0, m0 = int(span_start[:4]), int(span_start[5:7])
    y1, m1 = int(span_end[:4]), int(span_end[5:7])
    span = (y1 - y0) * 12 + (m1 - m0) + 1
    return sorted(months), max(span, 1)


def stats_for(trades, window, span_start):
    n = len(trades)
    if not n:
        return {"trades": 0}
    wins = sum(1 for t in trades if t["pnl"] > 0)
    net = sum(t["pnl"] for t in trades)
    months, span = months_span(trades, span_start, window[1])
    monthly = defaultdict(int)
    for t in trades:
        monthly[t["exit_day"][:7]] += t["pnl"]
    return {
        "trades": n,
        "wins": wins,
        "win_pct": round(100.0 * wins / n, 2),
        "net_usd": round(net / 100, 2),
        "avg_r": round(sum(t["r"] for t in trades) / n, 3),
        "net_per_month_usd": round(net / 100 / span, 2),
        "months_with_trades": len(months),
        "worst_month_usd": round(min(monthly.values()) / 100, 2) if monthly else None,
        "negative_months": sum(1 for v in monthly.values() if v < 0),
        "avg_hold_days": round(sum(t["hold_days"] for t in trades) / n, 2),
        "max_hold_days": max(t["hold_days"] for t in trades),
        "forced": sum(1 for t in trades if t["reason"] == "FORCED"),
        "same_day_stop": sum(1 for t in trades if t["reason"] == "STOP_SAMEDAY"),
        "stop_reasons": {r: sum(1 for t in trades if t["reason"] == r)
                         for r in sorted({t["reason"] for t in trades})},
    }


def main():
    out = Path(__file__).parent / "out"
    by_day, status_counts, n_sig = load_signals(out / "signals.jsonl")
    symbols = sorted({r["ticker"] for day in by_day for r in by_day[day]})
    # bars for every symbol that could appear (use collect stats universe)
    stats = json.loads((out / "collect_stats.json").read_text(encoding="utf-8"))
    universe = [s["symbol"] for s in stats["symbols"] if not s.get("error")]
    print(f"signals: {n_sig} total, READY-by-status: {status_counts.get('READY', 0)}; "
          f"universe: {len(universe)}", flush=True)
    bars, dates = load_bars(universe)
    print(f"bars loaded for {len(bars)} symbols, {len(dates)} dates", flush=True)

    results = {}
    for wname, window in (("discovery", DISCOVERY), ("holdout", HOLDOUT)):
        for scope in SCOPES:
            if scope == "COMBINED":
                cands = by_day
            else:
                cands = defaultdict(list)
                for day, recs in by_day.items():
                    keep = [r for r in recs if r["strategy"] == scope]
                    if keep:
                        cands[day] = keep
            for rr in (2.0, 2.5):
                span_start = min((d for d in cands if window[0] <= d <= window[1]),
                                 default=window[0])
                for nocap in (False, True):
                    trades, info = run_account(cands, bars, dates, rr,
                                               nocap=nocap, window=window)
                    key = f"{wname}|{scope}|rr{rr}|{'nocap' if nocap else 'cap'}"
                    results[key] = {"stats": stats_for(trades, window, span_start),
                                    "info": info, "trades": trades}
                    s = results[key]["stats"]
                    print(f"{key}: trades={s.get('trades', 0)} "
                          f"win%={s.get('win_pct')} net=${s.get('net_usd')} "
                          f"avgR={s.get('avg_r')} holds={s.get('avg_hold_days')}",
                          flush=True)

    (out / "sim_results.json").write_text(json.dumps(results, indent=1, default=str))
    print("wrote out/sim_results.json", flush=True)


if __name__ == "__main__":
    main()