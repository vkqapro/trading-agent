import pytest
from fastapi.testclient import TestClient
from src.decision import hermes_review as hr
from src.decision.ai_trade_desk import AITradeDeskStore


def response(rows):
    return [dict(id=r["id"], review_result="AI_APPROVED", rating=85, ai_reasoning="Test",
                 strengths=["level"], weaknesses=["volume"], risk_observations=["stale"]) for r in rows]


@pytest.fixture
def desk(tmp_path, monkeypatch):
    store = AITradeDeskStore(tmp_path / "test.db")
    store.ingest(dict(symbol="TEST", strategy="LP1", side="LONG", source_scan_id="scan_test",
                      entry=101, stop=99, target=105, rr=2, level=100, position_size=2,
                      level_type="support", setup_id="fixture",
                      scanner_status="CANDIDATE", lifecycle_status="ENTRY_TRIGGERED"), idempotency_key="one")

    async def stale(symbol):
        return dict(session={"freshness":"STALE"}, snapshot={}, preview="STALE_DATA")

    monkeypatch.setattr(hr, "evidence", stale)
    monkeypatch.setattr(hr, "ask_hermes", response)
    return store


def test_review_preserves_human_state(desk):
    job = hr.HermesReview()
    job.run(desk, desk.list())
    assert job.status()["published"] == 1
    card, = desk.list()
    assert card["status"] == "DISCOVERED"
    assert card["ai_review"]["rating"] == 85
    assert card["ai_review"]["review_result"] == "HUMAN_REVIEW_REQUIRED"
    assert job.start(desk)["status"] == "EMPTY"
    assert len(desk.review_history(card["proposal_id"])) == 1


def test_scan_and_open_session_evidence_are_separate():
    payload = dict(source_scan_id="stock-new", source_timestamp="2026-12-21T10:18:17-05:00",
                   source=dict(scan_5m_close=163.17, scan_5m_as_of="2026-12-21T10:00:00-05:00"))
    context = dict(snapshot=dict(current_price=168.97, current_price_timeframe="intraday_15m",
                                 current_price_timestamp="2026-12-18T15:45:00-05:00"),
                   session=dict(close=162.75, as_of="2026-12-21T15:20:00Z", complete=False))
    now = hr._et("2026-12-21T10:22:00-05:00")
    result = hr.stock_context(context, payload, now)
    assert result["scan"]["price"] == 163.17
    assert result["latest_intraday"]["price"] == 162.75
    assert result["latest_intraday"]["age_seconds"] == 120
    payload["source"] = {}
    assert "price" not in hr.stock_context(context, payload, now)["scan"]


def test_new_stock_observation_reopens_review_only(desk):
    job = hr.HermesReview()
    job.run(desk, desk.list())
    card, = desk.list()
    assert not desk.stock_review_pending(card)
    newer = desk.ingest(dict(card["source"], source_scan_id="new"), idempotency_key="two")
    assert desk.stock_review_pending(newer)
    job.run(desk, [newer])
    updated, = desk.list()
    assert updated["status"] == "DISCOVERED"
    assert updated["ai_review"]["reviewed_source_scan_id"] == "new"
    assert not desk.stock_review_pending(updated)


def test_concurrent_change(desk):
    cards = desk.list()
    cards[0]["revision"] -= 1
    job = hr.HermesReview()
    job.run(desk, cards)
    assert job.status()["failed"] == 1
    assert desk.list()[0]["ai_review_status"] != "COMPLETED"


def test_mismatched_analysis():
    with pytest.raises(ValueError):
        hr.validate(response([{"id":"another"}]), {"test"})


def test_masked_batch_retries_each_id_once(monkeypatch):
    rows = [{"id": str(i), "symbol": s} for i, s in enumerate(["SRAD", "LIN", "WMB", "CEG"])]
    calls = []

    def reply(batch):
        calls.append([r["id"] for r in batch])
        if len(batch) > 1 or batch[0]["symbol"] == "LIN":
            return hr.json.loads('["volume_filter_pass=***\n"missing comma"]')
        if batch[0]["symbol"] == "WMB":
            return response([rows[0]])
        return response(batch)

    monkeypatch.setattr(hr, "ask_hermes", reply)
    reviews, errors = hr.review_batch(rows, lambda **kwargs: None)
    assert calls == [["0", "1", "2", "3"], ["0"], ["1"], ["2"], ["3"]]
    assert set(reviews) == {"0", "3"}
    assert [e.split()[0] for e in errors] == ["LIN", "WMB"]


def test_no_retries_for_cli_failure(monkeypatch):
    def missing(rows):
        raise FileNotFoundError()

    monkeypatch.setattr(hr, "ask_hermes", missing)
    with pytest.raises(FileNotFoundError):
        hr.review_batch([{"id":"a"}], lambda **kwargs: pytest.fail("unexpected retry"))


def test_ask_hermes_retries_transient_profile_permission(monkeypatch):
    calls = []

    class Result:
        stdout = ('[{"id":"a","review_result":"AI_APPROVED","rating":85,'
                  '"ai_reasoning":["ok"],"strengths":["level"],'
                  '"weaknesses":["volume"],"risk_observations":["stale"]}]')

    monkeypatch.setattr(hr.shutil, "which", lambda _: "hermes.exe")
    monkeypatch.setattr(hr.time, "sleep", lambda _: None)

    def run(*args, **kwargs):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("profile lock")
        return Result()

    monkeypatch.setattr(hr.subprocess, "run", run)
    result = hr.ask_hermes([{"id": "a"}])
    assert result[0]["id"] == "a"
    assert len(calls) == 3


def test_human_only(tmp_path, monkeypatch):
    from dashboard_react import server
    monkeypatch.setattr(server, "_AI_TRADE_DESK_STORE", AITradeDeskStore(tmp_path / "empty.db"))
    monkeypatch.setattr(server, "_hermes_review", hr.HermesReview())
    client = TestClient(server.app)
    url = "/api/ai-trade-desk/hermes-review"
    headers = {"x-ai-trade-desk-role": "human"}
    assert client.post(url).status_code == 403
    assert client.post(url, headers=dict(headers, origin="https://example.org")).status_code == 403
    assert client.post(url, headers=headers).json()["status"] == "EMPTY"
