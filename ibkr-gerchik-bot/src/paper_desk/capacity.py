"""Screen cached LONG replay fills for capacity before tuning; never promotes a strategy."""
import argparse
import json
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date
from hashlib import sha256
from pathlib import Path

from .engine import CAPITAL, FEES, MAX_ATTEMPTS, PER_TRADE, SLIP, budget
from .market import publish
from .monthly import monthly
from .session_evidence import MIN_NET, STRETCH_NET


@dataclass
class MonthFills:
    fills: int = 0
    traded_days: int = 0
    positive_days: int = 0
    all_targets: int = 0
    all_stops: int = 0
    violations: dict[str, int] = field(default_factory=dict)


def _trade(trade):
    entry, stop, target, qty, exit_price, net = (trade[k] for k in ("entry", "stop", "target", "qty", "exit", "pnl"))
    if (any(type(v) is not int for v in (entry, stop, target, qty, exit_price, net))
            or not 0 < stop < entry < target or qty <= 0 or not 0 < exit_price <= target
            or net != (exit_price - entry) * qty - FEES):
        raise ValueError("Unsupported trade: expected long bracket replay with engine fees")
    risk = (entry - stop + SLIP) * qty + FEES
    violations = set()
    if 2 * (target - entry) < 5 * (entry - stop):
        violations.add("gross_rr_below_2_5")
    return (target - entry) * qty - FEES, risk, violations


def audit(rows):
    if any(date.fromisoformat(row["date"]).isoformat() != row["date"] for row in rows):
        raise ValueError("Expected canonical replay dates")
    metrics = monthly(rows, target=MIN_NET, stretch=STRETCH_NET)
    per_month = defaultdict(MonthFills)
    for row in rows:
        if row["net"] is None:
            continue
        m = per_month[row["date"][:7]]
        trades = row["trades"]
        if not isinstance(trades, list) or row["count"] != len(trades):
            raise ValueError("Replay trade count mismatch")
        seen, closed = set(), []
        for t in trades:
            target_net, risk, violations = _trade(t)
            if risk > min(PER_TRADE, budget(closed)):
                violations.add("risk_reservation")
            if t["entry"] * t["qty"] + FEES > CAPITAL + min(0, sum(closed)):
                violations.add("sleeve_cash")
            if t["symbol"] in seen:
                violations.add("repeated_symbol")
            if len(seen) >= MAX_ATTEMPTS:
                violations.add("filled_attempt_count")
            seen.add(t["symbol"])
            closed.append(t["pnl"])
            m.all_targets += target_net
            m.all_stops -= risk
            if violations:
                m.violations = dict(Counter(m.violations) + Counter(violations))
        if row["net"] != sum(closed):
            raise ValueError("Replay day net mismatch")
        m.fills += len(trades)
        m.traded_days += bool(trades)
        m.positive_days += row["net"] > 0
    for ym, row in metrics.items():
        partial = row["net"] is None
        m = per_month[ym]
        row.update(asdict(m))
        upside, downside = m.all_targets, m.all_stops
        row["common_target_probability_for_floor"] = (
            round((MIN_NET - downside) / (upside - downside), 4)
            if not partial and upside >= MIN_NET and upside > downside else None
        )
        if partial:
            state = "INCOMPLETE"
        elif m.violations:
            state = "RISK_POLICY_MISMATCH"
        elif upside < MIN_NET:
            state = "INSUFFICIENT_FIXED_FILL_CAPACITY"
        elif row["net"] < MIN_NET:
            state = "CAPACITY_ONLY_NET_MISSED"
        else:
            state = "FLOOR_OBSERVED_NOT_VALIDATED"
        row["verdict"] = state
    return metrics


def build(paths):
    studies, input_hashes = {}, {}
    for path in paths:
        if path.name in studies:
            raise ValueError("Study names must be unique")
        raw = path.read_bytes()
        data = json.loads(raw)
        arms = data["results"] if "results" in data else {"baseline": data["days"]}
        studies[path.name] = {label: audit(rows) for label, rows in arms.items()}
        input_hashes[path.name] = sha256(raw).hexdigest()
    return dict(mode="Research diagnostics only; overlapping retrospective months, never pooled",
                usd_cents=True, floor=MIN_NET, stretch=STRETCH_NET, studies=studies, input_sha256=input_hashes,
                assumptions="Fixed realized-in-replay fill list, quantities and entry prices. All-target exact limit; all-stop planned cost with modeled slip, no gaps. No rerouting or rescheduling.")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("inputs", nargs="+", type=Path)
    args = cli.parse_args()
    if any(p.resolve() == args.out.resolve() for p in args.inputs):
        cli.error("Output must not overwrite an input")
    report = build(args.inputs)
    publish(args.out, report)
    for study, arms in report["studies"].items():
        for arm, months in arms.items():
            print(study, arm, {m: r["verdict"] for m, r in months.items()})


if __name__ == "__main__":
    main()
