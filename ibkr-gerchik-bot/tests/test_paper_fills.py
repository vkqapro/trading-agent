from datetime import date
import pytest
from src.paper_desk.engine import Bar, closing, size
from src.paper_desk.minutes import MINUTE
from src.paper_desk.fills import trial

END = closing(date(2026, 12, 24))
AT = END.replace(hour=10, minute=7)
P = size("AMD", 10001, 9950, 50000)


def run(kind, *candles):
    tape = {AT + i * MINUTE: Bar(AT + i * MINUTE, *values, 100) for i, values in enumerate(candles)}
    return trial(kind, P, 10020, AT, tape, END)


def test_entry_reprices_and_resizes_without_borrowing():
    for kind in ("market", "confirm"):
        t = run(kind, (10040, 10500, 10030, 10400))
        assert t["entry"] == 10042 and t["qty"] < P.qty and t["reason"] == "TARGET"
        assert 2 * (t["target"] - t["entry"]) >= 5 * (t["entry"] - t["stop"])


def test_trigger_bar_ambiguity_and_expiry():
    assert run("confirm", (10000, 10500, 9900, 10100))["reason"] == "STOP"
    assert run("confirm", *[(10000, 10020, 9990, 10010)] * 5) is None
    assert run("limit", *[(10010, 10050, 10001, 10040)] * 5) is None
    assert run("confirm", (10000, 10010, 9940, 10000)) is None
    assert run("limit", (10010, 10030, 10005, 10020), (9900, 9999, 9890, 9990))["exit"] == 9898
    with pytest.raises(ValueError, match="AMD"):
        run("market", (10000, 10005, 9990, 10000))
