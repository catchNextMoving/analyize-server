from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import create_app


def test_analysis_search_needs_clarification_when_metadata_is_missing(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-001",
            "prompt_text": "Find similar chart windows.",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "needs_clarification"
    assert body["missing_fields"] == ["symbol", "interval", "date_range"]


def test_analysis_search_returns_ranked_candidates_with_fixture_adapters(monkeypatch) -> None:
    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    client = TestClient(create_app())

    response = client.post(
        "/api/v1/analysis/search",
        json={
            "request_id": "req-002",
            "thread_id": "thread-001",
            "user_message_id": "message-001",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "window_size": 48,
                "top_k": 3,
            },
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["query_features"] == {
        "source": "db_ohlcv",
        "window_size": 48,
        "dimension": 192,
        "feature_version": "embedding_v1",
        "candle_count": 48,
    }
    assert len(body["candidate_results"]) == 3
    assert 0 <= body["candidate_results"][0]["similarity_score"] <= 1
