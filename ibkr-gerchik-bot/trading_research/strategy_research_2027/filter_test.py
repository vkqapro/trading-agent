"""Filter research: can selection filters lift net WR toward/past 50%?

Filters (ex-ante justified, natural thresholds — NOT tuned to cross the gate):
  F1 TREND   : close > EMA50 and EMA50 rising vs 20 trading days ago
  F2 LEADER  : symbol 20d return >= cross-sectional median 20d return (same day)
  F3 BREADTH : fraction of universe with close > EMA50 >= 0.50 on signal day
  combos F1F2, F1F3, F2F3, F1F2F3, plus baseline (no filter)

Protocol: flags as-of signal_bar_date (data <= signal day close, no look-ahead).
Discovery and holdout both reported; credibility requires agreement in sign.
Capacity-constrained $5K sim (cap), rr=2.0 — identical to the committed report.
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

import pandas as pd

HARNESS = Path(r"C:/Users/Vitaly/Documents/GitHub/trading-agent/ibkr-gerchik-bot/trading_research/strategy_research_2027")
sys.path.insert(0, str(HARNESS))
import simulate as sim  # noqa: E402

OUT = Path(__file__).parent / "out"
DISCOVERY = ("2016-01-01", "2026-06-30")
HOLDOUT = ("2026-07-01", "2026-12-31")
SCOPES = ["LP1", "LP2", "PRB1", "PRB2", "COMBINED"]

by_day, status_counts, n_sig = sim.load_signals(OUT / "signals.jsonl")
stats = json.loads((OUT / "collect_stats.json").read_text(encoding="utf-8"))
universe = [s["symbol"] for s in stats["symbols"] if not s.get("error")]
bars, dates = sim.load_bars(universe)
print(f"bars: {len(bars)} symbols, {len(dates)} dates", flush=True)

# ---- per-symbol indicator series (as-of lookup helpers) -------------------
ema50 = {}      # sym -> (dates[], ema50[], above[], ret20[], ok[])
for sym, m in bars.items():
    ds = sorted(m)
    closes = pd.Series([m[d][3] for d in ds], index=pd.to_datetime(ds), dtype="float64")
    e = closes.ewm(span=50, adjust=False).mean()
    e20 = e.shift(20)
    r20 = closes.pct_change(20)
    above = (closes > e)
    ema50[sym] = {
        "dates": ds,
        "e": e.tolist(), "e20": e20.tolist(), "r20": r20.tolist(),
        "above": above.tolist(),
        "idx": {d: i for i, d in enumerate(ds)},
    }

# ---- per-date breadth + leader median -------------------------------------
above_by_date = defaultdict(list)
r20_by_date = defaultdict(list)
for sym, ind in ema50.items():
    for d, ab, r in zip(ind["dates"], ind["above"], ind["r20"]):
        if pd.notna(ab):
            above_by_date[d].append(bool(ab))
        if pd.notna(r):
            r20_by_date[d].append(float(r))
breadth = {d: sum(v) / len(v) for d, v in above_by_date.items() if v}
med_r20 = {d: float(pd.Series(v).median()) for d, v in r20_by_date.items() if v}
print(f"breadth days: {len(breadth)}, median r20 days: {len(med_r20)}", flush=True)


def flags_for(rec):
    """(trend, leader, breadth_ok) as-of signal_bar_date; None where data missing."""
    ind = ema50.get(rec["ticker"])
    d = rec["signal_bar_date"]
    if ind is None:
        return None
    i = ind["idx"].get(d)
    if i is None:  # no bar on signal day -> most recent prior bar
        prior = [x for x in ind["dates"] if x <= d]
        if not prior:
            return None
        i = ind["idx"][prior[-1]]
    e, e20, r20, ab = ind["e"][i], ind["e20"][i], ind["r20"][i], ind["above"][i]
    if pd.isna(e) or pd.isna(e20) or pd.isna(r20) or pd.isna(ab):
        return None
    trend = bool(ab) and e > e20
    leader = r20 >= med_r20.get(d, float("-inf"))
    br_ok = breadth.get(d, 0.0) >= 0.50
    return trend, leader, br_ok


# attach flags to every READY record once
flagged = 0
noflag = 0
for day, recs in by_day.items():
    kept = []
    for r in recs:
        f = flags_for(r)
        if f is None:
            noflag += 1
            continue
        r["_f"] = f
        kept.append(r)
        flagged += 1
    by_day[day] = kept
print(f"flagged: {flagged}, missing-data dropped: {noflag}", flush=True)

FILTERS = {
    "base":        lambda f: True,
    "F1_trend":    lambda f: f[0],
    "F2_leader":   lambda f: f[1],
    "F3_breadth":  lambda f: f[2],
    "F1F2":        lambda f: f[0] and f[1],
    "F1F3":        lambda f: f[0] and f[2],
    "F2F3":        lambda f: f[1] and f[2],
    "F1F2F3":      lambda f: f[0] and f[1] and f[2],
}


def apply_filter(fname):
    fn = FILTERS[fname]
    cands_all = defaultdict(list)
    for day, recs in by_day.items():
        keep = [r for r in recs if fn(r["_f"])]
        if keep:
            cands_all[day] = keep
    return cands_all


def scoped(cands, scope):
    if scope == "COMBINED":
        return cands
    out = defaultdict(list)
    for day, recs in cands.items():
        keep = [r for r in recs if r["strategy"] == scope]
        if keep:
            out[day] = keep
    return out


results = {}
for wname, window in (("discovery", DISCOVERY), ("holdout", HOLDOUT)):
    for fname in FILTERS:
        cands = apply_filter(fname)
        for scope in SCOPES:
            sc = scoped(cands, scope)
            span_start = min((d for d in sc if window[0] <= d <= window[1]), default=window[0])
            trades, info = sim.run_account(sc, bars, dates, 2.0, nocap=False, window=window)
            s = sim.stats_for(trades, window, span_start)
            key = f"{wname}|{fname}|{scope}"
            results[key] = s
            print(f"{key}: trades={s.get('trades',0)} win%={s.get('win_pct')} "
                  f"net=${s.get('net_usd')} mo=${s.get('net_per_month_usd')} "
                  f"worstMo=${s.get('worst_month_usd')} negMo={s.get('negative_months')} "
                  f"hold={s.get('avg_hold_days')}", flush=True)

(OUT / "filter_results.json").write_text(json.dumps(results, indent=1, default=str))
print("DONE wrote out/filter_results.json", flush=True)