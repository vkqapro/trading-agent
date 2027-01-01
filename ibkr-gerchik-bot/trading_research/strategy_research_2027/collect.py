"""Full-universe canonical signal collection (multiprocessing over symbols).

Writes out/signals.jsonl (one JSON record per LONG signal, all statuses) and
out/collect_stats.json (per-symbol scan diagnostics). Requires
verify_equivalence.py to have passed BEFORE results are used.
"""
from __future__ import annotations

import csv
import json
import sys
import time
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from fast_signals import REPO, make_params, resolve_bar_path, worker_scan  # noqa: E402

WORKERS = 14


def main():
    with (REPO / "config" / "STOCK_SYMBOLS.csv").open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    col0 = list(rows[0].keys())[0]
    symbols = [str(r[col0]).strip() for r in rows if str(r[col0]).strip()]
    payloads, skipped = [], []
    for s in symbols:
        (payloads.append((s, make_params(rr=2.0, equity=5_000.0)))
         if resolve_bar_path(s) else skipped.append(s))
    print(f"collecting {len(payloads)} symbols; skipped {len(skipped)}: {skipped}", flush=True)

    out = Path(__file__).parent / "out"
    out.mkdir(exist_ok=True)
    t0 = time.time()
    n_rec = 0
    stats_all = []
    with Pool(WORKERS) as pool, (out / "signals.jsonl").open("w", encoding="utf-8") as fh:
        for k, result in enumerate(pool.imap_unordered(worker_scan, payloads, chunksize=4), 1):
            for rec in result["records"]:
                fh.write(json.dumps(rec, default=str) + "\n")
                n_rec += 1
            stats_all.append({"symbol": result["symbol"], **result.get("stats", {}),
                              "error": result.get("error")})
            if k % 50 == 0 or k == len(payloads):
                print(f"  {k}/{len(payloads)} symbols, {n_rec} signals, "
                      f"{time.time() - t0:.0f}s elapsed", flush=True)
    (out / "collect_stats.json").write_text(json.dumps(
        {"skipped": skipped, "symbols": stats_all, "records": n_rec,
         "seconds": round(time.time() - t0, 1)}, indent=2))
    print(f"DONE {n_rec} signals in {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()