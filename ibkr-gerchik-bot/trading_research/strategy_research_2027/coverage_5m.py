"""5m bar coverage ranges per symbol (for intraday registry strategies)."""
import csv, glob, os
from pathlib import Path
BARS = str(Path(__file__).resolve().parents[2] / "memory" / "bars")
first, last, rows = {}, {}, {}
for f in glob.glob(os.path.join(BARS, "*__intraday_5m.csv")):
    sym = os.path.basename(f).split("__")[0]
    with open(f, newline="") as fh:
        r = csv.reader(fh)
        hdr = next(r)
        # find date/timestamp column
        di = 0
        for i, h in enumerate(hdr):
            if h.lower() in ("date", "timestamp", "t", "datetime", "time"):
                di = i
                break
        n = 0
        dmin, dmax = None, None
        for row in r:
            if not row:
                continue
            n += 1
            d = row[di][:10]
            if dmin is None or d < dmin:
                dmin = d
            if dmax is None or d > dmax:
                dmax = d
    first[sym], last[sym], rows[sym] = dmin, dmax, n
print("5m symbols:", len(first))
import collections
print("header sample:", next(iter(open(glob.glob(os.path.join(BARS,'*__intraday_5m.csv'))[0]))).strip())
starts = collections.Counter(v[:7] for v in first.values())
ends = collections.Counter(v[:7] for v in last.values())
print("start months:", sorted(starts.items())[:8], "...")
print("end months:", sorted(ends.items())[-8:])
# how many symbols have 5m covering Jul-Dec 2026 (holdout)?
ho = sum(1 for s in first if first[s] <= "2026-07-01" and last[s] >= "2026-12-01")
disc = sum(1 for s in first if first[s] <= "2025-01-01" and last[s] >= "2026-06-30")
print("5m covering full holdout window:", ho)
print("5m covering 2025-01..2026-06:", disc)
tot = sum(rows.values())
print("total 5m rows:", tot)