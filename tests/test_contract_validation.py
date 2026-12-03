from datetime import datetime, timedelta, timezone
from math import inf, nan

import pytest
from pydantic import ValidationError

from app.candle_features.models import FEATURE_VERSION, WindowFeature
from app.contracts.search import (
    AnalysisSearchRequest,
    DateRange,
    RerankWeights,
    SearchContext,
    SearchOptionRequest,
)
from app.market_data.models import Candle
from app.shared.enums import DistanceMetric, QuerySourceType, SearchProfile
from app.similarity_search.models import SearchOptions


def test_request_contract_rejects_unknown_fields_at_every_input_level() -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-extra",
                "unknown": True,
            }
        )

    with pytest.raises(ValidationError, match="extra_forbidden"):
        AnalysisSearchRequest.model_validate(
            {
                "request_id": "req-extra-nested",
                "search_options": {"topK": 10},
            }
        )


def test_source_chart_accepts_spring_alias_and_python_field_name() -> None:
    spring_request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-camel",
            "sourceChart": {"assetClass": "equity"},
        }
    )
    python_request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "req-snake",
            "source_chart": {"asset_class": "equity"},
        }
    )

    assert spring_request.source_chart is not None
    assert python_request.source_chart is not None
    assert spring_request.source_chart.asset_class == "equity"
    assert python_request.source_chart.asset_class == "equity"
    assert "sourceChart" in spring_request.model_dump(mode="json", by_alias=True)


@pytest.mark.parametrize("request_id", ["", "   "])
def test_request_contract_rejects_blank_request_id(request_id: str) -> None:
    with pytest.raises(ValidationError, match="string_too_short"):
        AnalysisSearchRequest(request_id=request_id)


def test_date_range_requires_timezone_orders_values_and_normalizes_to_utc() -> None:
    with pytest.raises(ValidationError, match="timezone offset"):
        DateRange(
            start_time=datetime(2024, 1, 1),
            end_time=datetime(2024, 1, 2),
        )

    with pytest.raises(ValidationError, match="later than"):
        DateRange(
            start_time=datetime(2024, 1, 2, tzinfo=timezone.utc),
            end_time=datetime(2024, 1, 1, tzinfo=timezone.utc),
        )

    value = DateRange.model_validate(
        {
            "start_time": "2024-01-01T09:00:00+09:00",
            "end_time": "2024-01-02T09:00:00+09:00",
        }
    )
    assert value.start_time.isoformat() == "2024-01-01T00:00:00+00:00"
    assert value.end_time.isoformat() == "2024-01-02T00:00:00+00:00"


@pytest.mark.parametrize("top_k", [1, 3, 9, 11, 100, 3000])
def test_search_options_accept_only_spring_result_limits(top_k: int) -> None:
    with pytest.raises(ValidationError, match="10, 20 or 30"):
        SearchOptionRequest(top_k=top_k)


def test_rerank_weights_require_finite_nonzero_total() -> None:
    with pytest.raises(ValidationError, match="at least one"):
        RerankWeights(
            price_shape=0,
            candle_shape=0,
            wick=0,
            volume_pattern=0,
            volatility=0,
        )

    with pytest.raises(ValidationError, match="finite"):
        RerankWeights(price_shape=nan)

    with pytest.raises(ValidationError, match="finite"):
        RerankWeights(price_shape=inf)


def test_search_context_validates_supported_dimension_and_range() -> None:
    payload = {
        "request_id": "req-context",
        "querySource": QuerySourceType.DB_OHLCV,
        "searchProfile": SearchProfile.FIXED_WINDOW,
        "windowSize": 12,
        "distanceMetric": DistanceMetric.L2,
        "featureVersion": FEATURE_VERSION,
        "featureVector": [0.0] * 48,
        "rangeStart": "2024-01-01T00:00:00+00:00",
        "rangeEnd": "2024-01-02T00:00:00+00:00",
    }
    context = SearchContext.model_validate(payload)
    assert len(context.feature_vector) == 48

    with pytest.raises(ValidationError, match="featureVector length"):
        SearchContext.model_validate({**payload, "featureVector": [0.0] * 4})

    with pytest.raises(ValidationError, match="rangeEnd"):
        SearchContext.model_validate(
            {
                **payload,
                "rangeStart": "2024-01-02T00:00:00+00:00",
                "rangeEnd": "2024-01-01T00:00:00+00:00",
            }
        )


def test_domain_models_reject_invalid_candles_features_and_search_options() -> None:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)

    with pytest.raises(ValueError, match="valid candle"):
        Candle(
            open_time=start,
            close_time=start + timedelta(hours=1),
            open=100,
            high=99,
            low=98,
            close=100,
        )

    with pytest.raises(ValueError, match="dimension must be 48"):
        WindowFeature(
            window_size=12,
            dimension=4,
            feature_version=FEATURE_VERSION,
            vector=[0.0] * 4,
        )

    with pytest.raises(ValueError, match="top_k"):
        SearchOptions(top_k=3)

    with pytest.raises(ValueError, match="candidate_pool_size"):
        SearchOptions(top_k=10, candidate_pool_size=5)


def test_frozen_domain_collections_are_converted_to_tuples() -> None:
    feature = WindowFeature(
        window_size=12,
        dimension=48,
        feature_version=FEATURE_VERSION,
        vector=[0.0] * 48,
    )
    options = SearchOptions(market_types=["SPOT"])

    assert isinstance(feature.vector, tuple)
    assert options.market_types == ("SPOT",)
