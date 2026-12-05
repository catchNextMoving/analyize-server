from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from idempotency_support import install_passthrough_idempotency

from app.application.bootstrap import build_analysis_service
from app.application.pipeline_policy import resolve_pipeline_defaults
from app.candle_features.models import FEATURE_VERSION, WindowFeature
from app.contracts.search import AnalysisSearchRequest, SearchResultsRequest
from app.core.config import get_settings
from app.main import create_app
from app.market_data.listings import candidate_listing_from_market
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, QuerySourceType, SearchProfile
from app.similarity_search.diversity import select_diverse_results
from app.similarity_search.engine_registry import SearchEngineRuntime
from app.similarity_search.execution import SearchExecutionService
from app.similarity_search.models import (
    CandidateSegment,
    PartialHistoryCandidates,
    SearchOptions,
)
from app.similarity_search.ranking import RankingService
from app.similarity_search.ranking_models import RankingWeights
from app.similarity_search.ranking_v2 import V2RankingStrategy


def _analysis_request(**overrides) -> AnalysisSearchRequest:
    payload = {
        "request_id": "req-v2-contract",
        "symbol": "BTCUSDT",
        "interval": "1h",
        "date_range": {
            "start_time": "2024-01-01T00:00:00+00:00",
            "end_time": "2024-01-03T00:00:00+00:00",
        },
        "search_options": {"search_profile": "fixed_window", "top_k": 10},
        **overrides,
    }
    return AnalysisSearchRequest.model_validate(payload)


def test_pipeline_version_defaults_to_v1_and_v2_uses_its_own_weight_defaults() -> None:
    v1 = resolve_pipeline_defaults(_analysis_request())
    v2 = resolve_pipeline_defaults(_analysis_request(search_pipeline_version="v2"))

    assert v1.search_pipeline_version == "v1"
    assert v1.search_options.rerank_weights.model_dump() == {
        "price_shape": 0.3,
        "candle_shape": 0.3,
        "wick": 0.2,
        "volume_pattern": 0.15,
        "volatility": 0.05,
    }
    assert v2.search_options.rerank_weights.model_dump() == {
        "price_shape": 0.82,
        "candle_shape": 0.07,
        "wick": 0.07,
        "volume_pattern": 0.02,
        "volatility": 0.02,
    }


def test_v2_defaults_preserve_explicit_weights_including_zero() -> None:
    request = _analysis_request(
        search_pipeline_version="v2",
        search_options={
            "search_profile": "fixed_window",
            "top_k": 10,
            "rerank_weights": {"price_shape": 0, "candle_shape": 1},
        },
    )

    weights = resolve_pipeline_defaults(request).search_options.rerank_weights

    assert weights.price_shape == 0
    assert weights.candle_shape == 1
    assert weights.wick == 0.07
    assert weights.volume_pattern == 0.02
    assert weights.volatility == 0.02


def test_progressive_checkpoint_preserves_v2_and_results_require_same_version() -> None:
    service = build_analysis_service()
    input_response = service.extract_input_pattern(
        _analysis_request(search_pipeline_version="v2")
    )

    assert input_response.search_context is not None
    assert input_response.effective_search_options is not None
    assert input_response.search_context.search_pipeline_version == "v2"
    assert input_response.effective_search_options.rerank_weights.model_dump() == {
        "price_shape": 0.82,
        "candle_shape": 0.07,
        "wick": 0.07,
        "volume_pattern": 0.02,
        "volatility": 0.02,
    }

    response = service.search_results(
        SearchResultsRequest(
            request_id="req-v2-contract",
            search_pipeline_version="v1",
            input_pattern=input_response.input_pattern,
            search_context=input_response.search_context,
            search_options=input_response.effective_search_options,
        )
    )

    assert response.status == "invalid_request"
    assert response.warnings[0].message == (
        "search_pipeline_version must match search_context.searchPipelineVersion"
    )


def test_progressive_http_rejects_pipeline_version_mismatch(monkeypatch) -> None:
    checkpoint = build_analysis_service().extract_input_pattern(
        _analysis_request(search_pipeline_version="v2")
    )
    assert checkpoint.input_pattern is not None
    assert checkpoint.search_context is not None
    assert checkpoint.effective_search_options is not None

    monkeypatch.setenv("SEARCH_REPOSITORY_BACKEND", "memory")
    get_settings.cache_clear()
    app = create_app()
    install_passthrough_idempotency(app)
    response = TestClient(app).post(
        "/api/v1/searches/results",
        headers={"Idempotency-Key": "chart-search:req-v2-contract:results"},
        json={
            "request_id": "req-v2-contract",
            "search_pipeline_version": "v1",
            "input_pattern": checkpoint.input_pattern.model_dump(
                mode="json", by_alias=True
            ),
            "search_context": checkpoint.search_context.model_dump(
                mode="json", by_alias=True
            ),
            "search_options": checkpoint.effective_search_options.model_dump(
                mode="json"
            ),
        },
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SEARCH_PIPELINE_VERSION_MISMATCH"


def test_search_execution_routes_each_request_to_its_repository() -> None:
    class SpyRepository:
        def __init__(self) -> None:
            self.calls = 0

        def search(self, query_feature, interval, options):
            self.calls += 1
            return []

    v1_repository = SpyRepository()
    v2_repository = SpyRepository()
    execution = SearchExecutionService(
        candidate_search=v1_repository,
        ranking_service=RankingService(),
        engine_runtimes={
            "v2": SearchEngineRuntime(
                v2_repository,
                RankingService(V2RankingStrategy()),
                result_selector=select_diverse_results,
            )
        },
    )
    feature = WindowFeature(12, 48, FEATURE_VERSION, [0.0] * 48)
    arguments = {
        "query_feature": feature,
        "query_candle_loader": list,
        "interval": CandleInterval.ONE_HOUR,
        "options": SearchOptions(),
        "rerank_weights": RankingWeights(),
        "query_source": QuerySourceType.IMAGE_EXTRACTED,
    }

    execution.execute(**arguments, pipeline_version="v1")
    execution.execute(**arguments, pipeline_version="v2")

    assert v1_repository.calls == 1
    assert v2_repository.calls == 1


@pytest.mark.parametrize("measured", [True, False])
@pytest.mark.parametrize(
    ("start", "end"), [(False, False), (True, False), (False, True), (True, True)]
)
def test_image_history_respects_available_price_channels_and_date_bounds(
    measured, start, end
):
    candles = _candles([100 + j for j in range(12)])
    channels = (tuple(i / 11 for i in range(12)),) * 4 if measured else ()
    feature = WindowFeature(12, 48, FEATURE_VERSION, [0.0] * 48, channels)
    calls = []

    class Repository:
        def search(self, query_feature, interval, options):
            calls.append("index")
            return []

    def history(_feature, _interval, options, *_):
        assert options.start_time_from == start_time and options.end_time_to == end_time
        calls.append("history")
        return []

    repository = Repository()
    ranking = RankingService(V2RankingStrategy())
    runtime = SearchEngineRuntime(
        repository,
        ranking,
        result_selector=select_diverse_results,
        history_search=history,
    )
    service = SearchExecutionService(
        repository, ranking, engine_runtimes={"v2": runtime}
    )
    start_time = candles[0].open_time if start else None
    end_time = candles[-1].close_time if end else None
    service.execute(
        query_feature=feature,
        query_candle_loader=list,
        interval=CandleInterval.ONE_HOUR,
        options=SearchOptions(
            candidate_intervals=(CandleInterval.ONE_HOUR,),
            start_time_from=start_time,
            end_time_to=end_time,
        ),
        rerank_weights=RankingWeights(),
        query_source=QuerySourceType.IMAGE_EXTRACTED,
        pipeline_version="v2",
    )
    assert calls == (["history"] if measured or (start and end) else ["index"])


def test_partial_history_is_combined_with_newer_fallback_windows():
    candles = _candles([100 + j for j in range(12)])
    feature = WindowFeature(12, 48, FEATURE_VERSION, [0.0] * 48)
    current = _candidate("current", candles, feature)
    earlier = replace(current, candidate_id="earlier")
    extra = _candidate("extra", candles, feature)

    class Repository:
        def search(self, query_feature, interval, options): return [current]  # fmt: skip

    repository = Repository()
    ranking = RankingService(V2RankingStrategy())
    runtime = SearchEngineRuntime(
        repository,
        ranking,
        result_selector=select_diverse_results,
        history_search=lambda *_: PartialHistoryCandidates([earlier, extra]),
    )
    service = SearchExecutionService(
        repository, ranking, engine_runtimes={"v2": runtime}
    )
    result = service.execute(
        query_feature=feature,
        query_candle_loader=lambda: candles,
        interval=CandleInterval.ONE_HOUR,
        options=SearchOptions(),
        rerank_weights=RankingWeights(),
        query_source=QuerySourceType.DB_OHLCV,
        pipeline_version="v2",
    )
    assert {r.candidate.candidate_id for r in result.results} == {"current", "extra"}


def test_v2_ranking_uses_persisted_fixed_feature_and_diversifies_overlap() -> None:
    candles = _candles([100 + index for index in range(12)])
    feature = WindowFeature(
        12,
        48,
        FEATURE_VERSION,
        [value for index in range(12) for value in (index / 11, 0.2, 0.1, 0.1)],
    )
    first = _candidate("a", candles, feature)
    shifted_candles = [
        Candle(
            open_time=candle.open_time + timedelta(hours=1),
            close_time=candle.close_time + timedelta(hours=1),
            open=candle.open,
            high=candle.high,
            low=candle.low,
            close=candle.close,
            volume=candle.volume,
            quote_volume=candle.quote_volume,
        )
        for candle in candles
    ]
    second = _candidate("b", shifted_candles, feature, listing=first.listing)
    ranked = RankingService(V2RankingStrategy()).rerank(
        query_candles=[],
        candidates=[second, first],
        weights=RankingWeights(1, 0, 0, 0, 0),
        query_source=QuerySourceType.IMAGE_EXTRACTED,
        query_feature=feature,
    )

    assert [result.candidate.candidate_id for result in ranked] == ["a", "b"]
    assert ranked[0].score == pytest.approx(1.0)
    assert [
        result.candidate.candidate_id for result in select_diverse_results(ranked, 10)
    ] == ["a"]


def _candles(closes: list[float]) -> list[Candle]:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    return [
        Candle(
            open_time=start + timedelta(hours=index),
            close_time=start + timedelta(hours=index + 1),
            open=close,
            high=close + 1,
            low=close - 1,
            close=close,
            volume=1,
            quote_volume=10,
        )
        for index, close in enumerate(closes)
    ]


def _candidate(
    candidate_id: str,
    candles: list[Candle],
    feature: WindowFeature,
    *,
    listing=None,
) -> CandidateSegment:
    return CandidateSegment(
        candidate_id=candidate_id,
        listing=listing
        or candidate_listing_from_market(
            symbol=candidate_id.upper(),
            exchange="BINANCE",
            market_type="USD_M_FUTURES",
        ),
        interval=CandleInterval.ONE_HOUR,
        search_profile=SearchProfile.FIXED_WINDOW,
        window_size=len(candles),
        start_time=candles[0].open_time,
        end_time=candles[-1].close_time,
        vector_distance=0.0,
        candles=candles,
        persisted_feature=feature,
    )
