import json

import pytest

from app.application.bootstrap import build_analysis_service
from app.candle_features.models import FEATURE_VERSION, WindowFeature
from app.contracts.search import (
    AnalysisSearchRequest,
    SearchResultsRequest,
)
from app.core.config import Settings
from app.core.deadline import SearchDeadlineExceeded
from app.core.monitoring import SearchMonitoring
from app.core.monitoring_logging import MonitoringJsonFormatter
from app.market_data.adapters.memory_candles import InMemoryMarketDataRepository
from app.shared.enums import CandleInterval, QuerySourceType
from app.shared.external_io import (
    RepositoryInvalidResponse,
    RepositoryTimeout,
    RepositoryUnavailable,
)
from app.similarity_search.execution import (
    SearchExecutionResult,
    SearchExecutionService,
)
from app.similarity_search.models import SearchOptions
from app.similarity_search.ports import (
    CandidateSearchRepository,
    FeatureTableNotFoundError,
)
from app.similarity_search.ranking import RankingService
from app.similarity_search.ranking_models import RankingDataError, RankingWeights


@pytest.mark.parametrize(
    ("candidate_error", "expected_status", "expected_warning"),
    [
        (
            FeatureTableNotFoundError("chart_window_feature_fixed_48"),
            "not_found",
            "feature_table_not_found",
        ),
        (
            RepositoryUnavailable("candidate repository unavailable"),
            "failed",
            "candidate_search_failed",
        ),
    ],
)
def test_search_execution_maps_expected_candidate_failures(
    candidate_error: Exception,
    expected_status: str,
    expected_warning: str,
) -> None:
    class FailingCandidateSearch(CandidateSearchRepository):
        def search(self, query_feature, interval, options):
            raise candidate_error

    result = _execute(
        FailingCandidateSearch(),
        query_candle_loader=_unexpected_query_candle_load,
    )

    assert result.status == expected_status
    assert [warning.code for warning in result.warnings] == [expected_warning]


def test_search_execution_maps_empty_candidates_to_not_found() -> None:
    class EmptyCandidateSearch(CandidateSearchRepository):
        def search(self, query_feature, interval, options):
            return []

    result = _execute(
        EmptyCandidateSearch(),
        query_candle_loader=_unexpected_query_candle_load,
    )

    assert result.status == "not_found"
    assert [warning.code for warning in result.warnings] == ["low_candidate_count"]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (RepositoryTimeout("private SQL must not escape"), "repository_timeout"),
        (
            RepositoryUnavailable("private host must not escape"),
            "repository_unavailable",
        ),
        (RepositoryInvalidResponse("invalid data"), "repository_invalid_response"),
    ],
)
def test_candidate_failure_reason_is_preserved_without_changing_wire_contract(
    error, reason, caplog
) -> None:
    class FailingCandidateSearch(CandidateSearchRepository):
        def search(self, query_feature, interval, options): raise error  # fmt: skip

    service = build_analysis_service(
        market_data=InMemoryMarketDataRepository(),
        candidate_search=FailingCandidateSearch(),
    )
    integrated = service.search(_analysis_request("req-integrated-failure"))
    progressive = service.search_results(
        _progressive_request("req-progressive-failure")
    )
    for response in (integrated, progressive):
        warning = next(
            warning
            for warning in response.warnings
            if warning.code == "candidate_search_failed"
        )
        assert "reason" not in warning.model_dump()
        assert "private" not in response.model_dump_json()
    execution = _execute(FailingCandidateSearch())
    assert execution.failure_reason == reason
    assert any(
        getattr(record, "failure_reason", None) == reason for record in caplog.records
    )
    record = next(
        record
        for record in caplog.records
        if getattr(record, "failure_reason", None) == reason
    )
    event = json.loads(
        MonitoringJsonFormatter(SearchMonitoring(Settings())).format(record)
    )
    assert event["failure_reason"] == reason
    assert event["failure_stage"] == "candidate_search"
    assert "private" not in json.dumps(event)
    assert integrated.status == "failed"
    assert progressive.status == "failed"
    assert progressive.result_set is None


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (RankingDataError("incompatible ranking data"), None),
        (SearchDeadlineExceeded(), "deadline_exhausted"),
    ],
)
def test_search_execution_maps_expected_ranking_failure(error, reason) -> None:
    class CandidateSearch(CandidateSearchRepository):
        def search(self, query_feature, interval, options):
            return [object()]

    class InvalidRankingService(RankingService):
        def rerank(
            self,
            query_candles,
            candidates,
            weights,
            query_source,
            query_feature=None,
        ):
            raise error

    result = _execute(CandidateSearch(), InvalidRankingService())

    assert result.status == "failed"
    assert [warning.code for warning in result.warnings] == ["ranking_failed"]
    assert result.failure_reason == reason


def test_search_execution_maps_query_candle_repository_failure() -> None:
    class CandidateSearch(CandidateSearchRepository):
        def search(self, query_feature, interval, options):
            return [object()]

    result = _execute(
        CandidateSearch(),
        query_candle_loader=lambda: _raise_query_candle_failure(),
    )

    assert result.status == "failed"
    assert [warning.code for warning in result.warnings] == [
        "market_data_lookup_failed"
    ]


def test_search_execution_does_not_swallow_unexpected_candidate_error() -> None:
    class BrokenCandidateSearch(CandidateSearchRepository):
        def search(self, query_feature, interval, options):
            raise RuntimeError("candidate programming bug")

    with pytest.raises(RuntimeError, match="candidate programming bug"):
        _execute(BrokenCandidateSearch())


def test_api_flows_share_empty_candidate_outcome_with_existing_outer_contracts() -> (
    None
):
    class EmptyCandidateSearch(CandidateSearchRepository):
        def search(self, query_feature, interval, options):
            return []

    service = build_analysis_service(
        market_data=InMemoryMarketDataRepository(),
        candidate_search=EmptyCandidateSearch(),
    )
    integrated = service.search(_analysis_request("req-integrated-empty"))
    progressive = service.search_results(_progressive_request("req-progressive-empty"))

    assert integrated.status == "not_found"
    assert progressive.status == "ok"
    assert progressive.result_set is not None
    assert progressive.result_set.status == "not_found"
    assert [warning.code for warning in integrated.warnings][-1:] == [
        "low_candidate_count"
    ]
    assert [warning.code for warning in progressive.warnings] == ["low_candidate_count"]


def _execute(
    candidate_search: CandidateSearchRepository,
    ranking_service: RankingService | None = None,
    query_candle_loader=None,
) -> SearchExecutionResult:
    return SearchExecutionService(
        candidate_search=candidate_search,
        ranking_service=ranking_service or RankingService(),
    ).execute(
        query_feature=WindowFeature(
            window_size=48,
            dimension=48 * 4,
            feature_version=FEATURE_VERSION,
            vector=[0.0] * (48 * 4),
        ),
        query_candle_loader=query_candle_loader or (lambda: []),
        interval=CandleInterval.ONE_HOUR,
        options=SearchOptions(),
        rerank_weights=RankingWeights(),
        query_source=QuerySourceType.IMAGE_EXTRACTED,
    )


def _raise_query_candle_failure():
    raise RepositoryUnavailable("query candle repository unavailable")


def _unexpected_query_candle_load():
    raise AssertionError("query candles must load only after candidates are available")


def _analysis_request(request_id: str) -> AnalysisSearchRequest:
    return AnalysisSearchRequest.model_validate(
        {
            "request_id": request_id,
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00+00:00",
                "end_time": "2024-01-03T00:00:00+00:00",
            },
            "search_options": {
                "search_profile": "fixed_window",
                "top_k": 10,
            },
        }
    )


def _progressive_request(request_id: str) -> SearchResultsRequest:
    input_response = build_analysis_service().extract_input_pattern(
        _analysis_request(request_id)
    )
    assert input_response.input_pattern is not None
    assert input_response.search_context is not None
    assert input_response.effective_search_options is not None
    return SearchResultsRequest(
        request_id=request_id,
        input_pattern=input_response.input_pattern,
        search_context=input_response.search_context,
        search_options=input_response.effective_search_options,
    )
