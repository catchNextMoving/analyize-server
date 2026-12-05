import pytest

from app.application.bootstrap import build_analysis_service
from app.chart_interpretation.metadata.chart_metadata import ChartMetadataExtractor
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.contracts.search import (
    AnalysisSearchRequest,
    SearchResultsRequest,
    WarningMessage,
)
from app.market_data.ports import MarketDataRepository, MarketSymbolRepository
from app.shared.enums import WarningCode
from app.shared.external_io import ProviderUnavailable, RepositoryUnavailable
from app.similarity_search.ranking import RankingService
from app.similarity_search.ranking_models import RankingDataError


def test_provider_metadata_failure_returns_structured_failed_response() -> None:
    class FailingMetadataExtractor(ChartMetadataExtractor):
        def extract(self, request, image_bytes=None, image_filename=None):
            raise ProviderUnavailable("metadata provider unavailable")

    response = build_analysis_service(
        metadata_extractor=FailingMetadataExtractor(),
    ).search(_analysis_request("req-metadata-provider-failed"))

    assert response.status == "failed"
    assert [warning.code for warning in response.warnings] == [
        "metadata_extraction_failed"
    ]


def test_metadata_failure_without_usable_fallback_returns_structured_failed_response() -> (
    None
):
    class FailedMetadataExtractor(ChartMetadataExtractor):
        def extract(self, request, image_bytes=None, image_filename=None):
            return ExtractedChartMetadata(
                symbol=None,
                interval=None,
                date_range=None,
                warnings=[
                    WarningMessage(
                        code=WarningCode.METADATA_EXTRACTION_FAILED,
                        message="metadata extraction failed",
                    )
                ],
            )

    response = build_analysis_service(
        metadata_extractor=FailedMetadataExtractor(),
    ).search(_analysis_request("req-metadata-warning-failed"))

    assert response.status == "failed"
    assert [warning.code for warning in response.warnings] == [
        "metadata_extraction_failed"
    ]


def test_metadata_failure_warning_preserves_usable_structured_fallback() -> None:
    class FallbackMetadataExtractor(ChartMetadataExtractor):
        def extract(self, request, image_bytes=None, image_filename=None):
            return ExtractedChartMetadata(
                symbol=request.symbol,
                interval=request.interval,
                date_range=request.date_range,
                warnings=[
                    WarningMessage(
                        code=WarningCode.METADATA_EXTRACTION_FAILED,
                        message="supplemental metadata extraction failed",
                    )
                ],
            )

    response = build_analysis_service(
        metadata_extractor=FallbackMetadataExtractor(),
    ).search(_analysis_request("req-metadata-structured-fallback"))

    assert response.status == "ok"
    assert [warning.code for warning in response.warnings][0] == (
        "metadata_extraction_failed"
    )


def test_unexpected_metadata_error_is_not_swallowed() -> None:
    class BrokenMetadataExtractor(ChartMetadataExtractor):
        def extract(self, request, image_bytes=None, image_filename=None):
            raise RuntimeError("metadata programming bug")

    with pytest.raises(RuntimeError, match="metadata programming bug"):
        build_analysis_service(
            metadata_extractor=BrokenMetadataExtractor(),
        ).search(_analysis_request("req-metadata-programming-error"))


def test_market_symbol_repository_failure_returns_structured_failed_response() -> None:
    class FailingMarketSymbolRepository(MarketSymbolRepository):
        def find_by_symbol(self, symbol, *, exchange=None):
            raise RepositoryUnavailable("market symbol repository unavailable")

        def find_by_base_asset(self, base_asset, *, exchange=None):
            raise AssertionError("base-asset fallback must not run")

    response = build_analysis_service(
        market_symbol_repository=FailingMarketSymbolRepository(),
    ).search(_analysis_request("req-market-symbol-failed"))

    assert response.status == "failed"
    assert [warning.code for warning in response.warnings] == [
        "market_symbol_lookup_failed"
    ]


def test_progressive_query_candle_reload_failure_is_not_treated_as_empty_data() -> None:
    request = _progressive_request("req-progressive-candle-reload-failed")

    class FailingMarketDataRepository(MarketDataRepository):
        def get_candles(
            self,
            symbol,
            interval,
            start_time,
            end_time,
            *,
            exchange=None,
            market_type=None,
        ):
            raise RepositoryUnavailable("query candle reload unavailable")

    response = build_analysis_service(
        market_data=FailingMarketDataRepository(),
    ).search_results(request)

    assert response.status == "failed"
    assert response.result_set is None
    assert [warning.code for warning in response.warnings] == [
        "market_data_lookup_failed"
    ]


def test_unexpected_progressive_query_candle_reload_error_is_not_swallowed() -> None:
    request = _progressive_request("req-progressive-candle-reload-bug")

    class BrokenMarketDataRepository(MarketDataRepository):
        def get_candles(
            self,
            symbol,
            interval,
            start_time,
            end_time,
            *,
            exchange=None,
            market_type=None,
        ):
            raise RuntimeError("query candle reload programming bug")

    with pytest.raises(RuntimeError, match="query candle reload programming bug"):
        build_analysis_service(
            market_data=BrokenMarketDataRepository(),
        ).search_results(request)


@pytest.mark.parametrize("progressive", [False, True])
def test_ranking_data_failure_returns_structured_failed_response(
    progressive: bool,
) -> None:
    class InvalidRankingService(RankingService):
        def rerank(
            self,
            query_candles,
            candidates,
            weights,
            query_source,
            query_feature=None,
        ):
            raise RankingDataError("incompatible ranking data")

    service = build_analysis_service(ranking_service=InvalidRankingService())
    if progressive:
        response = service.search_results(
            _progressive_request("req-progressive-ranking-failed")
        )
    else:
        response = service.search(_analysis_request("req-integrated-ranking-failed"))

    assert response.status == "failed"
    assert [warning.code for warning in response.warnings][-1:] == ["ranking_failed"]


def test_unexpected_ranking_error_is_not_swallowed() -> None:
    class BrokenRankingService(RankingService):
        def rerank(
            self,
            query_candles,
            candidates,
            weights,
            query_source,
            query_feature=None,
        ):
            raise RuntimeError("ranking programming bug")

    with pytest.raises(RuntimeError, match="ranking programming bug"):
        build_analysis_service(
            ranking_service=BrokenRankingService(),
        ).search(_analysis_request("req-ranking-programming-error"))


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
