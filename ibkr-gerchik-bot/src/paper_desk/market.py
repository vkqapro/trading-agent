"""Read existing IBKR collector CSVs without importing the application or writing its stores."""

import csv
import json
import os
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from uuid import uuid4

from src.symbol_universe import load_stock_symbols
from .engine import Bar, ET, STEP, closing

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / "runtime" / "paper_desk"
BARS = ROOT / "memory" / "bars"
WATCH = "AAPL AMD AMZN AVGO BAC C CRM CSCO DIS GOOGL INTC JPM META MSFT MU NFLX NVDA ORCL PLTR QCOM TSLA UBER WMT XOM".split()


def universe():
    return sorted(set(load_stock_symbols()) & set(WATCH))


def publish(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid4().hex}.tmp")
    tmp.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
    os.replace(tmp, path)


def cents(price):
    return int((Decimal(str(price)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def read_days(symbols, asof=None):
    days = defaultdict(dict)
    errors = []
    for symbol in symbols:
        try:
            data = defaultdict(list)
            with (BARS / f"{symbol}__intraday_5m.csv").open(encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    if asof and not row["date"].startswith(asof.date().isoformat()):
                        continue
                    t = datetime.fromisoformat(row["date"])
                    if t.utcoffset() is None:
                        raise ValueError("naive time")
                    t = t.astimezone(ET)
                    end = closing(t.date())
                    if not end or not end.replace(hour=9, minute=30) <= t < end:
                        continue
                    if asof and (t.date() != asof.date() or t + STEP > asof):
                        continue
                    data[t.date()].append(
                        Bar(
                            t,
                            *(cents(row[k]) for k in ("open", "high", "low", "close")),
                            int(float(row["volume"])),
                        )
                    )
            for day, rows in data.items():
                days[day][symbol] = rows
        except (OSError, KeyError, TypeError, ArithmeticError, ValueError, csv.Error):
            errors.append(symbol)
    return days, errors
