"""Equivalence + data-integrity proof for the fast collector.

Checks (all must pass before any research result is trusted):
  A. _add_metrics prefix stability: metrics on full frame truncated == metrics
     computed on the truncated raw frame (causality => the precompute is exact).
  B. Fast pivot levels == canonical _pivot_levels on the truncated frame.
  C. Fast pipeline signals == canonical pipeline signals (full dict equality on
     kept fields) on sampled symbol-days: signal-rich days (found via fast pass,
     confirmed via canonical) + blind random days.
  D. One-pass (4 strategies, side_filter=LONG) == per-strategy canonical
     adapter-style calls (subset equality), justifying the single-pass collector.
  E. Data integrity: NaN scan, overnight-gap/split artifact scan, universe
     resolution against config/STOCK_SYMBOLS.csv.
"""
from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from fast_signals import (  # noqa: E402
    BARS, REPO, KEEP_FIELDS, MINIMUM_BARS,
    _add_metrics, _detect_signals, _passes_filters, _pivot_levels,
    ScreenerParams, bucket_levels, load_frame, make_params, resolve_bar_path,
    scan_symbol, tolerance_for, build_pivots,
)

PARAMS = ScreenerParams(**make_params(rr=2.0, equity=5_000.0))
random.seed(20270101)


def canonical_day(symbol: str, raw: pd.DataFrame, i: int, params: ScreenerParams):
    """Canonical path exactly as the adapter runs it for an as-of day."""
    trunc_raw = raw.iloc[: i + 1].reset_index(drop=True)
    prepared = _add_metrics(trunc_raw)
    ok, reasons, metrics = _passes_filters(prepared, {}, params)
    if not ok:
        return [], prepared, ok
    levels = _pivot_levels(prepared, k=params.pivot_k, min_touches=params.min_touches,
                           tolerance_atr=params.level_tolerance_atr)
    signals = _detect_signals(symbol, prepared, levels, params, metrics=metrics,
                              entry_day_partial=True)
    return signals, prepared, ok


def fast_day(symbol: str, prepared: pd.DataFrame, pivots, idx_list, i: int, params: ScreenerParams):
    trunc = prepared.iloc[: i + 1]
    ok, reasons, metrics = _passes_filters(trunc, {}, params)
    if not ok:
        return [], ok
    hi = i - params.pivot_k
    import bisect
    cut = bisect.bisect_right(idx_list, hi)
    if len(trunc) < (params.pivot_k * 2 + 5):
        levels = []
    else:
        levels = bucket_levels(pivots[:cut],
                               tolerance_for(prepared, i, params.level_tolerance_atr),
                               params.min_touches)
    signals = _detect_signals(symbol, trunc, levels, params, metrics=metrics,
                              entry_day_partial=True)
    return signals, ok


def norm(sig: dict) -> dict:
    return {k: sig.get(k) for k in KEEP_FIELDS}


def main():
    config = REPO / "config" / "STOCK_SYMBOLS.csv"
    with config.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv_rows := __import__("csv").DictReader(fh))
    col0 = list(rows[0].keys())[0] if rows else "symbol"
    symbols_cfg = [str(r[col0]).strip() for r in rows if str(r[col0]).strip()]
    print(f"config symbols: {len(symbols_cfg)}")

    # ---- E1: universe resolution -------------------------------------------------
    unresolved = [s for s in symbols_cfg if resolve_bar_path(s) is None]
    dotted = [s for s in symbols_cfg if "." in s]
    dotted_resolved = [s for s in dotted if resolve_bar_path(s) is not None]
    print(f"E1 unresolved config symbols: {len(unresolved)} {unresolved[:10]}")
    print(f"E1 dotted symbols: {len(dotted)} resolved: {len(dotted_resolved)} sample={dotted[:5]}")

    # sample symbols: spread across the config list deterministically
    step = max(1, len(symbols_cfg) // 24)
    sample = symbols_cfg[::step][:24]
    sample = [s for s in sample if resolve_bar_path(s) is not None]
    print(f"sample symbols ({len(sample)}): {sample[:8]} ...")

    fails = {"A": 0, "B": 0, "C": 0, "D": 0}
    checked = {"A": 0, "B": 0, "C": 0, "C_signal_days": 0, "D": 0}
    t0 = time.time()

    for sym in sample:
        path = resolve_bar_path(sym)
        raw = load_frame(path)
        prepared = _add_metrics(raw)
        n = len(prepared)
        if n < MINIMUM_BARS + 5:
            continue
        pivots, idx_list = build_pivots(prepared, PARAMS.pivot_k)

        # signal-rich days via fast pass (used only to SELECT days to verify)
        fast = scan_symbol(sym, PARAMS, path)
        rec_days = {}
        for rec in fast["records"]:
            d = rec["entry_day"]
            rec_days.setdefault(d, []).append(rec)
        all_days = [str(pd.Timestamp(prepared['date'].iloc[i]).date()) for i in range(MINIMUM_BARS - 1, n)]
        sig_days = sorted(rec_days.keys())
        pick_sig = random.sample(sig_days, min(6, len(sig_days))) if sig_days else []
        pick_rand = random.sample([d for d in all_days if d not in rec_days],
                                  min(6, len(all_days) - len(rec_days)))
        idx_of = {d: i for i, d in enumerate(all_days)}

        for day in pick_sig + pick_rand:
            i = idx_of[day]
            is_sig = day in rec_days
            # A: metrics prefix stability
            trunc_raw = raw.iloc[: i + 1].reset_index(drop=True)
            m_full = prepared.iloc[: i + 1].reset_index(drop=True)
            m_trunc = _add_metrics(trunc_raw)
            same = True
            for col in m_full.columns:
                a = pd.to_numeric(m_full[col], errors="coerce").to_numpy(np.float64)
                b = pd.to_numeric(m_trunc[col], errors="coerce").to_numpy(np.float64)
                if a.shape != b.shape or not (np.array_equal(a, b, equal_nan=True)):
                    same = False
                    break
            checked["A"] += 1
            if not same:
                fails["A"] += 1
                print(f"A FAIL {sym} {day}")

            # B: levels equality
            c_sig, c_prep, c_ok = canonical_day(sym, raw, i, PARAMS)
            f_sig, f_ok = fast_day(sym, prepared, pivots, idx_list, i, PARAMS)
            c_levels = _pivot_levels(c_prep.copy(), k=PARAMS.pivot_k, min_touches=PARAMS.min_touches,
                                     tolerance_atr=PARAMS.level_tolerance_atr)
            import bisect
            cut = bisect.bisect_right(idx_list, i - PARAMS.pivot_k)
            f_levels = bucket_levels(pivots[:cut],
                                     tolerance_for(prepared, i, PARAMS.level_tolerance_atr),
                                     PARAMS.min_touches)
            checked["B"] += 1
            if c_ok != f_ok or len(c_levels) != len(f_levels) or any(
                cl != fl for cl, fl in zip(c_levels, f_levels)
            ):
                fails["B"] += 1
                print(f"B FAIL {sym} {day} ok={c_ok}/{f_ok} levels={len(c_levels)}/{len(f_levels)}")

            # C: signal equality (full kept-field dicts)
            checked["C"] += 1
            if is_sig:
                checked["C_signal_days"] += 1
            c_norm = sorted((norm(s) for s in c_sig), key=lambda d: json.dumps(d, sort_keys=True, default=str))
            f_norm = sorted((norm(s) for s in f_sig), key=lambda d: json.dumps(d, sort_keys=True, default=str))
            if c_norm != f_norm:
                fails["C"] += 1
                print(f"C FAIL {sym} {day}: canonical={len(c_norm)} fast={len(f_norm)}")
                if c_norm and f_norm:
                    for a, b in zip(c_norm, f_norm):
                        if a != b:
                            diff = {k: (a.get(k), b.get(k)) for k in KEEP_FIELDS if a.get(k) != b.get(k)}
                            print("   diff:", diff)
                            break

        # D: one-pass vs per-strategy canonical-style calls (2 signal days if any)
        for day in pick_sig[:2]:
            i = idx_of[day]
            trunc_raw = raw.iloc[: i + 1].reset_index(drop=True)
            prep = _add_metrics(trunc_raw)
            ok, _, metrics = _passes_filters(prep, {}, PARAMS)
            if not ok:
                continue
            levels = _pivot_levels(prep.copy(), k=PARAMS.pivot_k, min_touches=PARAMS.min_touches,
                                   tolerance_atr=PARAMS.level_tolerance_atr)
            one = _detect_signals(sym, prep, levels, PARAMS, metrics=metrics, entry_day_partial=True)
            for strat in ("LP1", "LP2", "PRB1", "PRB2"):
                p1 = ScreenerParams(**{**make_params(), "strategies": (strat,)})
                per = _detect_signals(sym, prep, levels, p1, metrics=metrics, entry_day_partial=True)
                one_s = [norm(s) for s in one if s["strategy"] == strat]
                per_n = [norm(s) for s in per]
                checked["D"] += 1
                j1 = sorted(json.dumps(x, sort_keys=True, default=str) for x in one_s)
                j2 = sorted(json.dumps(x, sort_keys=True, default=str) for x in per_n)
                if j1 != j2:
                    fails["D"] += 1
                    print(f"D FAIL {sym} {day} {strat}: one={len(one_s)} per={len(per_n)}")

    print(f"\nchecked: {checked}")
    print(f"fails:   {fails}")
    print(f"elapsed: {time.time() - t0:.1f}s")
    ok = all(v == 0 for v in fails.values()) and checked["C"] > 100 and checked["C_signal_days"] >= 20
    print("VERDICT:", "EQUIVALENT" if ok else "NOT-EQUIVALENT")

    # ---- E2: data integrity over ALL daily files ---------------------------------
    print("\nE2 data integrity scan ...")
    nan_syms, gap_syms = [], []
    worst = []
    files = sorted(BARS.glob("*__daily.csv"))
    for f in files:
        sym = f.name.split("__")[0]
        try:
            df = load_frame(f)
        except Exception as exc:
            print(f"E2 load fail {sym}: {exc}")
            continue
        if df[["open", "high", "low", "close"]].isna().any().any():
            nan_syms.append(sym)
        o = df["open"].to_numpy(np.float64)
        c = df["close"].to_numpy(np.float64)
        if len(df) > 1:
            gap = np.abs(o[1:] / c[:-1] - 1.0)
            gap = gap[np.isfinite(gap)]
            n20 = int((gap > 0.20).sum())
            n40 = int((gap > 0.40).sum())
            if n20:
                gap_syms.append((sym, n20, n40))
            if len(gap):
                worst.append((float(gap.max()), sym, str(df['date'].iloc[0]), str(df['date'].iloc[-1])))
    worst.sort(reverse=True)
    print(f"E2 NaN symbols: {len(nan_syms)} {nan_syms[:10]}")
    print(f"E2 symbols with >20% overnight gaps: {len(gap_syms)}")
    for sym, n20, n40 in sorted(gap_syms, key=lambda x: -x[1])[:12]:
        print(f"   {sym}: >20%: {n20}  >40%: {n40}")
    print("E2 worst single overnight gaps:")
    for g, sym, d0, d1 in worst[:8]:
        print(f"   {sym} {g:.2f} (history {d0}..{d1})")
    out = {"fails": fails, "checked": checked, "verdict": "EQUIVALENT" if ok else "NOT-EQUIVALENT",
           "nan_symbols": nan_syms, "gap_symbols": gap_syms,
           "worst_gaps": [{"gap": g, "symbol": s} for g, s, _, _ in worst[:20]],
           "unresolved": unresolved}
    (Path(__file__).parent / "verify_results.json").write_text(json.dumps(out, indent=2, default=str))


if __name__ == "__main__":
    main()