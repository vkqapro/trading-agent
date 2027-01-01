"""Historical timing check only. Never write to the prospective journal."""

from datetime import date, timedelta
import json

from .engine import STEP, FLATTEN, closing
from .market import STATE, publish, read_days
from .replay import replay_day, summary
from .shadow import VERSION, advance
from .walk_forward import strength, sensitivity


def delayed(series, day):
    end = closing(day)
    at = end.replace(hour=10, minute=5)
    state, evidence = None, {}
    while at <= end - FLATTEN + STEP:
        state, evidence = advance(state, evidence, series, at + timedelta(seconds=65), sorted(series))
        at += STEP
    return state


def compare(through):
    ref = json.loads((STATE / f"walk-forward-{through}.json").read_text(encoding="utf-8"))
    data, errors = read_days(ref["universe"])
    if errors:
        raise ValueError(f"Unavailable history: {errors}")
    matched = {"original": [], "delayed": []}
    unresolved = []
    for old in ref["results"]["strength"][ref["training_size"] :]:
        key = old["date"]
        if key in ref["excluded_incomplete"]:
            continue
        day = date.fromisoformat(key)
        series = {s: data[day][s] for s in ref["baskets"][key]}
        if replay_day(series, day, scanner=strength) != old:
            raise ValueError(f"Cannot reproduce original strength result on {key}")
        result = delayed(series, day)
        if result["net"] is None:
            unresolved.append(key)
            continue
        matched["original"].append(old)
        matched["delayed"].append(result)
    if not matched["original"]:
        raise ValueError("No matched results")
    totals = {k: summary(v) | sensitivity(v) for k, v in matched.items()}
    report = dict(
        mode="Historical timing sensitivity, not forward observations or IBKR fills",
        units="USD cents",
        through=str(through),
        version=VERSION,
        excluded_before=ref["excluded_incomplete"],
        unresolved=unresolved,
        totals=totals,
        results=matched,
    )
    publish(STATE / f"timing-{through}.json", report)
    return report


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", required=True, type=date.fromisoformat)
    result = compare(parser.parse_args().through)
    print(json.dumps({k: result[k] for k in ("totals", "unresolved")}, indent=2))
