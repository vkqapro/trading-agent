"""Mean-reversion dip research. Contrarian, high win-rate, sub-2.5 R:R. Research only; no TWS or orders.

The breakout/momentum families were rejected on negative out-of-sample edge. Mean reversion is the
untested structural direction: buy a liquid stock that has pulled back below its session VWAP on a
bullish bar, target reversion to the VWAP, stop below the dip low. Planned reward per unit risk is
emergent and often below 1, which the relaxed mandate permits (only the 5% daily risk ceiling is fixed).
"""

import json
from collections import defaultdict
from datetime import date

from src.symbol_universe import load_stock_symbols
from .engine import (
    CAPITAL,
    FEES,
    MAX_ATTEMPTS,
    PER_TRADE,
    Plan,
    SLIP,
    STEP,
    budget,
    closing,
    contiguous,
    entry_window,
)
from .holdout import sessions
from .market import STATE, publish, read_days
from .monthly import STRETCH, TARGET, monthly
from .replay import replay_day, summary
from .walk_forward import sensitivity


def vwap(bars):
    """Session volume-weighted average price in integer cents; None when there is no volume."""
    num = den = 0
    for b in bars:
        num += ((b.high + b.low + b.close) // 3) * b.volume
        den += b.volume
    return num // den if den else None


def plan_for(symbol, entry, stop, target, available, cash):
    """Size a bracket with an explicit mean-reversion target; mirrors engine.size risk limits."""
    if not 0 < stop < entry or target <= entry:
        return None
    gap = entry - stop
    qty = min(
        (min(PER_TRADE, available) - FEES) // (gap + SLIP),
        (min(CAPITAL, cash) - FEES) // entry,
    )
    if qty > 0:
        return Plan(symbol, entry, stop, target, qty)
    return None


def dip_scanner(*, min_depth=20, uptrend=False, min_rr=0.5, min_reward=20, one_r=False):
    """Return a replay_day-compatible scanner for VWAP dip reversion.

    min_depth: minimum pullback below session VWAP, in basis points of VWAP.
    uptrend: require the prior bar to have closed at or above the prior VWAP (a dip from strength).
    min_rr: minimum planned reward/risk; trades with less room to revert are skipped.
    min_reward: minimum cents of reward above entry.
    one_r: target the farther of VWAP and entry+1R, so planned R:R is never below 1.
    """
    if min_depth < 0 or min_rr <= 0 or min_reward < 0:
        raise ValueError("Invalid mean-reversion parameters")

    def picks(series, at, closed, used):
        if not entry_window(at) or len(used) >= MAX_ATTEMPTS:
            return []
        cash = CAPITAL + min(0, sum(closed))
        avail = budget(closed)
        choices = []
        for symbol, rows in series.items():
            if symbol in used or not contiguous(rows, at):
                continue
            bars = rows
            last, prev = bars[-1], bars[-2]
            v = vwap(bars)
            if v is None or last.close >= v:
                continue
            depth_bp = (v - last.close) * 10_000 // v
            if depth_bp < min_depth:
                continue
            if last.close <= last.open:  # need a bullish reversal bar off the dip
                continue
            if last.close * last.volume < 100_000_000:
                continue
            if uptrend:
                v_prev = vwap(bars[:-1])
                if v_prev is None or prev.close < v_prev:
                    continue
            entry = last.close + 1
            stop = last.low - 1
            gap = entry - stop
            if gap < 2:
                continue
            target = v if not one_r else max(v, entry + gap)
            if target < entry + min_reward:
                continue
            rr = (target - entry) / gap
            if rr < min_rr:
                continue
            plan = plan_for(symbol, entry, stop, target, avail, cash)
            if plan:
                choices.append((-(target - entry), symbol, plan))
        return [p for _, _, p in sorted(choices)]

    return picks


def study():
    """Run a pre-specified mean-reversion grid on the Q4 2026 five-minute cache. Research only."""
    names = sorted(set(load_stock_symbols()))
    calendar = sessions(date(2026, 10, 1), date(2027, 1, 1))
    dates = [d for d in calendar if d.month >= 10]
    data = {d: {} for d in dates}
    for i in range(0, len(names), 20):
        batch, errors = read_days(names[i : i + 20])
        if errors:
            raise ValueError(f"Intraday errors: {errors}")
        for d in dates:
            data[d].update(batch.get(d, {}))
    arms = {
        "dip20": dict(min_depth=20),
        "dip40": dict(min_depth=40),
        "dip20_up": dict(min_depth=20, uptrend=True),
        "dip40_up": dict(min_depth=40, uptrend=True),
        "dip20_1r": dict(min_depth=20, one_r=True, min_rr=1.0),
    }
    results = defaultdict(list)
    scanners = {name: dip_scanner(**kwargs) for name, kwargs in arms.items()}
    for d in dates:
        series = data[d]
        if not series:
            continue
        for name in arms:
            results[name].append(replay_day(series, d, scanner=scanners[name]))
    excluded = sorted({r["date"] for rows in results.values() for r in rows if r["net"] is None})
    totals = {}
    for k, rows in results.items():
        paired = [r for r in rows if r["date"] not in excluded]
        totals[k] = summary(paired) | sensitivity(paired)
    report = dict(
        mode="Historical only; USD cents; mean-reversion dip family; not a fresh holdout",
        target=TARGET,
        stretch=STRETCH,
        configured=names,
        excluded_from_paired=excluded,
        paired=totals,
        monthly={k: monthly(v) for k, v in results.items()},
        results=results,
    )
    publish(STATE / "meanrev-q4-2026.json", report)
    return report


if __name__ == "__main__":
    r = study()
    print("excluded", r["excluded_from_paired"])
    for key, stats in r["paired"].items():
        print(key, {k: stats[k] for k in ("count", "wins", "net", "rate")})
        print("   monthly", {m: v["net"] for m, v in r["monthly"][key].items()})
