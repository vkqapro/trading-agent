from datetime import date
import pytest
from src.paper_desk.monthly import monthly
from src.paper_desk.holdout import sessions


def test_losing_days_allowed_but_not_missing_dates():
    days: list[dict] = [dict(date=str(d), net=0) for d in sessions(date(2026, 4, 1), date(2026, 5, 1))]
    days[0]["net"] = -5000
    days[1]["net"] = 104999
    assert monthly(days)["2026-04"]["met"] is False
    days[1]["net"] = 105000
    assert monthly(days)["2026-04"]["met"] is True
    assert monthly(days)["2026-04"]["stretch_met"] is False
    days[1]["net"] = 505000
    assert monthly(days)["2026-04"]["stretch_met"] is True
    assert monthly(days[:-1])["2026-04"]["met"] is None
    with pytest.raises(ValueError):
        monthly(days + days[:1])
    days[2]["net"] = None
    assert monthly(days)["2026-04"]["net"] is None
