"""Synthetic unit tests for simulate.run_account — engine conventions."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from simulate import CAPITAL, DAILY, FEES, SLIP, run_account  # noqa: E402


def sig(sym, day, strategy="LP1", planned=100.0, entry=100.0, stop=98.0, score=1.0):
    return {"ticker": sym, "strategy": strategy, "side": "LONG", "entry_day": day,
            "planned_entry_price": planned, "entry_price": entry, "stop_price": stop,
            "score": score, "status": "READY"}


def bars_from(spec):
    """spec: {sym: {date: (o,h,l,c)}} in dollars -> cents."""
    return {s: {d: tuple(int(round(x * 100)) for x in v) for d, v in days.items()}
            for s, days in spec.items()}


DATES = ["2026-07-01", "2026-07-02", "2026-07-03", "2026-07-06", "2026-07-07"]
W = ("2026-07-01", "2026-07-07")


def cands(*recs):
    out = {}
    for r in recs:
        out.setdefault(r["entry_day"], []).append(r)
    return out


def test_target_exit():
    b = bars_from({"AAA": {"2026-07-01": (100, 101, 99.5, 100.5),
                           "2026-07-02": (100.5, 105, 100, 104)}})
    # entry 100, stop 98, gap=2, rr=2 -> target=104; day2 high 105 > 104 -> TARGET at 104
    trades, _ = run_account(cands(sig("AAA", "2026-07-01")), b, DATES, rr=2.0, window=W)
    assert len(trades) == 1, trades
    t = trades[0]
    assert t["reason"] == "TARGET" and t["exit"] == 10400, t
    # qty = min((2500-200)//(200+2), (500000-200)//10000) = min(11, 49) = 11
    assert t["qty"] == 11, t
    assert t["pnl"] == (10400 - 10000) * 11 - FEES, t
    assert t["pnl"] > 0
    print("PASS target_exit", t["pnl"], t["qty"])


def test_stop_and_gap_through():
    b = bars_from({"AAA": {"2026-07-01": (100, 101, 99.5, 100.5),
                           "2026-07-02": (100, 100.5, 97, 97.5)}})
    trades, _ = run_account(cands(sig("AAA", "2026-07-01")), b, DATES, rr=2.0, window=W)
    t = trades[0]
    assert t["reason"] == "STOP" and t["exit"] == 9800 - SLIP, t  # low<=stop, open>stop
    assert t["pnl"] == (9798 - 10000) * t["qty"] - FEES
    assert t["pnl"] < 0
    print("PASS stop", t["reason"], t["exit"], t["pnl"])

    # gap-through: next open below stop -> exit at open - SLIP
    b2 = bars_from({"AAA": {"2026-07-01": (100, 101, 99.5, 100.5),
                            "2026-07-02": (96, 96.5, 95, 96)}})
    trades, _ = run_account(cands(sig("AAA", "2026-07-01")), b2, DATES, rr=2.0, window=W)
    t = trades[0]
    assert t["reason"] == "STOP_GAP" and t["exit"] == 9600 - SLIP, t
    print("PASS gap_through", t["exit"])


def test_adverse_first():
    # same bar touches both stop and target -> STOP wins
    b = bars_from({"AAA": {"2026-07-01": (100, 101, 99.5, 100.5),
                           "2026-07-02": (100, 106, 97, 105)}})
    trades, _ = run_account(cands(sig("AAA", "2026-07-01")), b, DATES, rr=2.0, window=W)
    t = trades[0]
    assert t["reason"] == "STOP", t
    print("PASS adverse_first", t["reason"])


def test_open_gap_reject_and_sameday():
    # entry day opens below stop -> no trade
    b = bars_from({"AAA": {"2026-07-01": (97, 101, 96, 100.5)}})
    trades, info = run_account(cands(sig("AAA", "2026-07-01")), b, DATES, rr=2.0, window=W)
    assert trades == [] and info["rejects"].get("open_gap") == 1, (trades, info)
    print("PASS open_gap_reject")

    # entry day low <= stop (open above stop) -> same-day stop-out
    b = bars_from({"AAA": {"2026-07-01": (100, 101, 97.5, 98.5)}})
    trades, _ = run_account(cands(sig("AAA", "2026-07-01")), b, DATES, rr=2.0, window=W)
    t = trades[0]
    assert t["reason"] == "STOP_SAMEDAY" and t["exit"] == 9800 - SLIP, t
    print("PASS same_day_stop", t["reason"])


def test_budget_and_sizing():
    # two candidates same day, each risk ~$25 -> both fit in $250 budget
    b = bars_from({"AAA": {"2026-07-01": (100, 100.5, 99, 100)},
                   "BBB": {"2026-07-01": (50, 50.5, 49, 50)}})
    cs = cands(sig("AAA", "2026-07-01", planned=100, entry=100, stop=98, score=2.0),
               sig("BBB", "2026-07-01", planned=50, entry=50, stop=48, score=1.0))
    trades, info = run_account(cs, b, DATES, rr=2.0, window=W)
    # both enter (budget 250 >= 2x~25); AAA scored higher -> first
    held = info["rejects"]
    assert held.get("budget", 0) == 0, info
    print("PASS budget_two_fit", [t["symbol"] for t in trades])

    # qty cap: entry 100, stop 99.9 -> gap=10c, target=100.20; bar must stay
    # between stop and target on the entry day so the position carries
    b2 = bars_from({"AAA": {"2026-07-01": (100, 100.15, 99.95, 100.1)}})
    trades, _ = run_account(cands(sig("AAA", "2026-07-01", planned=100, entry=100, stop=99.9)),
                            b2, DATES, rr=2.0, window=W)
    assert len(trades) == 1 and trades[0]["reason"] == "FORCED", trades
    t = trades[0]
    assert t["qty"] == min((2500 - FEES) // (10 + SLIP), (CAPITAL - FEES) // 10000), t
    assert t["qty"] == 49  # cash cap binds: (500000-200)//10000 = 49
    assert t["exit"] == 10010 - SLIP  # forced at 07-01 close 100.10
    print("PASS sizing_and_forced", t["qty"], t["exit"])


def test_gap_up_entry_slip():
    # open 100.4 > planned 100 -> effective entry 100.4, +SLIP -> 100.42
    b = bars_from({"AAA": {"2026-07-01": (100.4, 101, 100, 100.8)}})
    trades, _ = run_account(cands(sig("AAA", "2026-07-01", planned=100.0, entry=100.4, stop=98)),
                            b, DATES, rr=2.0, window=W)
    t = trades[0]
    assert t["entry"] == 10042, t  # 100.4*100 + 2
    print("PASS gap_up_slip", t["entry"])


def test_rr25_target():
    b = bars_from({"AAA": {"2026-07-01": (100, 101, 99.5, 100.5),
                           "2026-07-02": (100.5, 106, 100, 105)}})
    trades, _ = run_account(cands(sig("AAA", "2026-07-01")), b, DATES, rr=2.5, window=W)
    t = trades[0]
    # gap=200c, target = 10000 + ceil(2.5*200) = 10500; high 106 > 105 -> TARGET
    assert t["target"] == 10500 and t["reason"] == "TARGET" and t["exit"] == 10500, t
    print("PASS rr25_target", t["target"])


def test_daily_loss_reset():
    """Regression: prior-day realized losses must NOT block later-day entries.

    Day 1: 10 same-day stop-outs (MAX_ATTEMPTS cap) ~= $242 losses.
    Day 2: S11 stops out (bug: trimmed to qty 2 by stale budget; fix: full).
    Day 3: S12 must trade on a FRESH $250 budget.
    Bug signature (seen in the wild): cumulative losses pin day_losses at
    exactly DAILY (budget trimming equalizes them), available stays 0 and
    every later candidate is rejected -> the account never trades again."""
    syms = [f"S{i:02d}" for i in range(1, 11)]
    spec = {s: {"2026-07-01": (100, 100.5, 97.5, 98.5)} for s in syms}
    spec["S11"] = {"2026-07-02": (100, 100.5, 97.5, 98.5)}
    spec["S12"] = {"2026-07-03": (100, 101, 99, 100.5),
                   "2026-07-06": (100.5, 105, 100, 104)}
    b = bars_from(spec)
    cs = ([sig(s, "2026-07-01") for s in syms]
          + [sig("S11", "2026-07-02"), sig("S12", "2026-07-03")])
    trades, info = run_account(cands(*cs), b, DATES, rr=2.0, window=W)
    d1 = [t for t in trades if t["exit_day"] == "2026-07-01"]
    assert len(d1) == 10, (len(d1), info)
    s12 = [t for t in trades if t["symbol"] == "S12"]
    assert len(s12) == 1 and s12[0]["reason"] == "TARGET" \
        and s12[0]["exit_day"] == "2026-07-06", (trades, info)
    assert len(trades) == 12, (len(trades), info)
    print("PASS daily_loss_reset", len(trades), "trades; S12 target on",
          s12[0]["exit_day"])


if __name__ == "__main__":
    test_target_exit()
    test_stop_and_gap_through()
    test_adverse_first()
    test_open_gap_reject_and_sameday()
    test_budget_and_sizing()
    test_gap_up_entry_slip()
    test_rr25_target()
    test_daily_loss_reset()
    print("ALL SIM TESTS PASS")