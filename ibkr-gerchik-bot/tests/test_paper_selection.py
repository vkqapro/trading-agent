from datetime import date
from src.paper_desk.engine import Bar, STEP, closing
from src.paper_desk.selection import shortlist


def test_shortlist_uses_only_closed_bars_and_prior_volume():
    at = closing(date(2026, 12, 1)).replace(hour=10, minute=5)

    def bars(v):
        return [Bar(at - (7 - i) * STEP, 10000, 10150, 9990, 10100, v) for i in range(7)]

    data = {"A": bars(100000), "B": bars(200000), "C": bars(300000), "D": bars(500000)[:-1]}
    history = {"A": [350000] * 10, "B": [1400000] * 10, "C": [200000] * 4}
    ranked, liquid = shortlist(data, at, history)
    assert ranked == ["A", "B"] and liquid == ["B", "A"]
    data["B"].append(Bar(at, 10100, 15000, 10000, 15000, 9000000))
    assert shortlist(data, at, history) == (ranked, liquid)
    assert history["A"] == [350000] * 10
