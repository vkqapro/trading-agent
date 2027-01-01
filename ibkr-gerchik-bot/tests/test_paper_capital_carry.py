from datetime import datetime

import pytest

from src.paper_desk.engine import ET, Plan
from src.paper_desk.ledger import Blocked, Book


def test_new_session_resets_daily_budget_not_strategy_capital(tmp_path):
    path = tmp_path / 'orders.db'
    book = Book(path)
    first = datetime(2026, 12, 28, 10, 5, tzinfo=ET)
    next_day = first.replace(day=29)
    plan = Plan('AMD', 9997, 9977, 10047, 100)
    item = book.reserve(first, plan, 4391, [1, 2, 3])
    book.finish(item, -4000)
    book.db.close()
    reopened = Book(path)
    try:
        assert reopened.day(next_day)['remaining'] == 50000
        with pytest.raises(Blocked, match='Risk limit'):
            reopened.reserve(next_day, plan, 4391, [4, 5, 6])
        assert reopened.active() is None
        smaller = Plan('AMD', 9997, 9977, 10047, 99)
        assert reopened.reserve(next_day, smaller, 4391, [7, 8, 9])['qty'] == 99
    finally:
        reopened.db.close()
