from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from app.application.bootstrap import build_analysis_service
from app.application.clarification import with_missing_chart_metadata_warning
from app.application.progressive.checkpoint import SearchCheckpointBuilder
from app.application.progressive.restoration import QueryCandleLoader
from app.application.request import RequestResolutionFailure, ResolvedSearchRequest
from app.application.responses import SearchResponseMapper
from app.application.search_mapping import ranking_weights, search_result
from app.chart_interpretation.image.chart_image_validation import (
    ChartImageKind,
    ChartImageValidation,
)
from app.contracts.search import AnalysisSearchRequest, RerankWeights, WarningMessage
from app.contracts.versions import CONTEXT_SCHEMA_VERSION
from app.core.canonical import canonical_json_hash
from app.market_data.adapters.memory_candles import build_fixture_candles
from app.market_data.listings import candidate_listing_from_market
from app.query_preparation.models import PreparedQuery
from app.shared.enums import CandleInterval, QuerySourceType, SearchProfile, WarningCode
from app.similarity_search.models import CandidateSegment
from app.similarity_search.ranking_models import RankedCandidate, SimilarityScores


@pytest.fixture
def search_request() -> AnalysisSearchRequest:
    return AnalysisSearchRequest.model_validate(
        {
            "request_id": "component-contract",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00Z",
                "end_time": "2024-01-03T00:00:00Z",
            },
            "search_options": {"search_profile": "fixed_window", "top_k": 10},
        }
    )


@pytest.mark.parametrize(
    ("source", "explanation"),
    [
        (QuerySourceType.DB_OHLCV, "reranked from source OHLCV"),
        (
            QuerySourceType.IMAGE_EXTRACTED,
            "image-extracted volume and volatility weights disabled",
        ),
        (
            QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL,
            "missing tail candles patched from image structure",
        ),
    ],
)
def test_ranked_candidate_mapping_preserves_identity_scores_and_source_explanation(
    source, explanation
) -> None:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    end = datetime(2024, 1, 3, tzinfo=timezone.utc)
    candidate = CandidateSegment(
        candidate_id="internal-feature-row",
        listing=candidate_listing_from_market(
            symbol="BTCUSDT", exchange="BINANCE", market_type="USD_M_FUTURES"
        ),
        interval=CandleInterval.ONE_HOUR,
        search_profile=SearchProfile.FIXED_WINDOW,
        window_size=48,
        start_time=start,
        end_time=end,
        vector_distance=0.123456789,
        candles=build_fixture_candles(
            "BTCUSDT", CandleInterval.ONE_HOUR, start_time=start
        ),
    )
    result = search_result(
        RankedCandidate(
            candidate=candidate,
            rank=2,
            distance=0.123457,
            score=0.812345,
            scores=SimilarityScores(0.812345, 0.9, 0.8, 0.7, 0.6, 0.5),
            query_source=source,
        )
    )
    assert result.rank == 2
    assert result.distance == 0.123457
    assert result.score == result.scores.total == 0.812345
    assert result.candidate_listing.listing_id == "binance-perp-btcusdt"
    assert result.chart_data_ref == (
        "ohlcv:binance-perp-btcusdt:1h:2024-01-01T00:00:00+00:00:2024-01-03T00:00:00+00:00"
    )
    assert explanation in result.explanation
    assert result.scores.model_dump() == {
        "total": 0.812345,
        "price_shape": 0.9,
        "candle_shape": 0.8,
        "wick": 0.7,
        "volume_pattern": 0.6,
        "volatility": 0.5,
    }


def test_ranking_weight_conversion_preserves_custom_weights() -> None:
    converted = ranking_weights(
        RerankWeights(
            price_shape=2.5, candle_shape=0, wick=0, volume_pattern=0, volatility=0
        )
    )
    assert converted.price_shape == 2.5
    assert (
        converted.candle_shape
        == converted.wick
        == converted.volume_pattern
        == converted.volatility
        == 0
    )


def test_missing_chart_metadata_warning_factory_deduplicates_existing_code() -> None:
    existing = WarningMessage(
        code=WarningCode.MISSING_CHART_METADATA,
        message="diagnostic context",
    )

    assert with_missing_chart_metadata_warning([existing]) == [existing]
    assert [warning.code for warning in with_missing_chart_metadata_warning()] == [
        WarningCode.MISSING_CHART_METADATA
    ]


@pytest.mark.parametrize(
    "kind",
    [
        ChartImageKind.REPLACEMENT_REQUIRED,
        ChartImageKind.UNREADABLE,
        ChartImageKind.FAILED,
    ],
)
def test_image_admission_failure_stops_provider_calls_and_maps_consistently(
    search_request, kind
) -> None:
    validator = Mock()
    validator.validate.return_value = ChartImageValidation(kind)
    metadata = Mock()
    intent = Mock()
    service = build_analysis_service(
        image_validator=validator,
        metadata_extractor=metadata,
        search_intent_resolver=intent,
    )
    failure = service.request_resolver.resolve(search_request, image_bytes=b"invalid")
    assert isinstance(failure, RequestResolutionFailure)
    metadata.extract.assert_not_called()
    intent.resolve.assert_not_called()
    mapper = SearchResponseMapper()
    integrated = mapper.request_failure(failure)
    progressive = mapper.input_pattern_failure(integrated)
    assert progressive.request_id == integrated.request_id == search_request.request_id
    assert progressive.status == integrated.status == failure.status
    assert progressive.warnings == integrated.warnings == failure.warnings
    assert progressive.missing_fields == (
        [] if kind == ChartImageKind.FAILED else ["image"]
    )


def test_checkpoint_builder_keeps_legacy_payload_unbound_and_binds_v2_options(
    search_request,
) -> None:
    service = build_analysis_service()
    resolved = service.request_resolver.resolve(search_request)
    assert isinstance(resolved, ResolvedSearchRequest)
    prepared = service.query_preparation.prepare(
        metadata=resolved.metadata,
        market_symbol=resolved.market_symbol,
        image_bytes=None,
    )
    assert isinstance(prepared, PreparedQuery)
    kwargs = dict(
        request=resolved.request,
        prepared=prepared,
        metadata=resolved.metadata,
        market_symbol=resolved.market_symbol,
    )
    builder = SearchCheckpointBuilder()
    legacy_pattern, legacy_context = builder.build_payload(**kwargs)
    checkpoint = builder.build(**kwargs)
    assert legacy_context.effective_search_options_hash is None
    assert checkpoint.search_context.context_schema_version == CONTEXT_SCHEMA_VERSION
    assert checkpoint.effective_options_hash == canonical_json_hash(
        checkpoint.effective_options.model_dump(mode="json", by_alias=True)
    )
    assert (
        checkpoint.search_context.effective_search_options_hash
        == checkpoint.effective_options_hash
    )
    assert checkpoint.input_pattern == legacy_pattern
    assert checkpoint.search_context.model_dump(
        exclude={"context_schema_version", "effective_search_options_hash"}
    ) == legacy_context.model_dump(
        exclude={"context_schema_version", "effective_search_options_hash"}
    )


@pytest.mark.parametrize("source", list(QuerySourceType))
def test_checkpoint_candle_reload_uses_full_market_identity_only_for_db_source(
    search_request, source
) -> None:
    checkpoint = build_analysis_service().extract_input_pattern(search_request)
    context = checkpoint.search_context.model_copy(update={"query_source": source})
    repository = Mock()
    repository.get_candles.return_value = []
    assert QueryCandleLoader(repository).load(context, CandleInterval.ONE_HOUR) == []
    if source == QuerySourceType.DB_OHLCV:
        repository.get_candles.assert_called_once_with(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            start_time=search_request.date_range.start_time,
            end_time=search_request.date_range.end_time,
            exchange=context.source_chart.exchange,
            market_type=context.market_type,
        )
    else:
        repository.get_candles.assert_not_called()


def test_service_responses_do_not_share_mutable_development_warnings(
    search_request,
) -> None:
    service = build_analysis_service()
    first = service.search(search_request)
    warning = next(
        w for w in first.warnings if w.code == WarningCode.DEVELOPMENT_ADAPTER
    )
    expected = warning.message
    warning.message = "changed by response consumer"
    second = service.search(search_request)
    assert (
        next(
            w.message
            for w in second.warnings
            if w.code == WarningCode.DEVELOPMENT_ADAPTER
        )
        == expected
    )
