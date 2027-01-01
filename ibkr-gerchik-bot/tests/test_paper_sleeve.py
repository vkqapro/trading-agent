from contextlib import closing
from datetime import timedelta

import pytest

from src.paper_desk.engine import budget, scan
from src.paper_desk.ledger import Blocked, Book
from test_paper_desk import sample


def test_smaller_sleeve_sizes_and_reserves_the_same_bracket_more_conservatively(tmp_path):
    bars = sample()
    at = bars[-1].at + timedelta(minutes=5)
    normal, = scan({'AMD': bars}, at, [], set())
    reduced, = scan({'AMD': bars}, at, [], set(), capital=500_000)
    assert reduced.qty < normal.qty and reduced.risk <= 2500 < normal.risk
    assert reduced.target == normal.target
    assert 2 * (reduced.target - reduced.entry) >= 5 * (reduced.entry - reduced.stop)
    with closing(Book(tmp_path / 'small.sqlite3', capital=500_000).db) as db:
        assert db.execute('SELECT capital FROM sleeve').fetchone() == (500_000,)
    book = Book(tmp_path / 'small.sqlite3', capital=500_000)
    with closing(book.db):
        assert book.day(at)['remaining'] == 25_000
        with pytest.raises(Blocked, match='Risk limit'):
            book.reserve(at, normal, 4391, [11, 12, 13])
        book.reserve(at, reduced, 4391, [11, 12, 13])
        assert book.day(at)['remaining'] == 25_000 - reduced.risk
    with pytest.raises(Blocked, match='persisted ledger'):
        Book(tmp_path / 'small.sqlite3')
    assert budget([-1000, 10000], capital=500_000) == 24_000
