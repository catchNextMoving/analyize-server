import pytest
from pydantic import ValidationError

from app.application.progressive.progressive_contract import (
    ProgressiveContractValidator,
)
from app.candle_features.models import FEATURE_VERSION
from app.contracts.search import (
    EffectiveSearchOptionRequest,
    InputPattern,
    SearchContext,
    SearchResultsRequest,
)
from app.contracts.versions import (
    CONTEXT_SCHEMA_VERSION,
    IMAGE_PRICE_CONTEXT_SCHEMA_VERSION,
    OBSERVED_PRICE_CONTEXT_SCHEMA_VERSION,
)
from app.core.canonical import canonical_json_hash


def _valid_request() -> SearchResultsRequest:
    options = EffectiveSearchOptionRequest.model_validate(
        {
            "search_profile": "fixed_window",
            "distance_metric": "l2",
            "window_size": 12,
            "top_k": 10,
        }
    )
    options_hash = canonical_json_hash(options.model_dump(mode="json", by_alias=True))
    return SearchResultsRequest(
        request_id="req-progressive-contract",
        input_pattern=InputPattern(
            asset_class="crypto",
            market="BINANCE_USDT_FUTURES",
            point_count=12,
        ),
        search_context=SearchContext(
            request_id="req-progressive-contract",
            query_source="db_ohlcv",
            search_profile="fixed_window",
            window_size=12,
            distance_metric="l2",
            feature_version=FEATURE_VERSION,
            context_schema_version=CONTEXT_SCHEMA_VERSION,
            effective_search_options_hash=options_hash,
            feature_vector=[0.0] * 48,
        ),
        search_options=options,
    )


def test_validator_accepts_complete_v2_contract() -> None:
    result = ProgressiveContractValidator().validate(_valid_request())

    assert result.violations == ()
    assert result.domain_failure is None
    assert result.http_conflict is None


def _image_payload():
    payload = _valid_request().model_dump(mode="json", by_alias=True)
    payload["search_pipeline_version"] = "v2"
    context = payload["search_context"]
    context.update(
        searchPipelineVersion="v2",
        querySource="image_extracted",
        contextSchemaVersion=IMAGE_PRICE_CONTEXT_SCHEMA_VERSION,
    )
    context["imagePriceChannels"] = [[v] * 17 for v in (0.4, 0.8, 0.1, 0.6)]
    return payload


def test_observed_checkpoint_roundtrip_preserves_holes_and_checks_its_schema():
    payload = _image_payload()
    context = payload["search_context"]
    context["imagePriceMask"] = [True] * 8 + [False] + [True] * 9
    legacy_schema = SearchResultsRequest.model_validate(payload)
    assert (
        ProgressiveContractValidator().validate(legacy_schema).http_conflict.code
        == "CONTEXT_SCHEMA_VERSION_MISMATCH"
    )
    context["contextSchemaVersion"] = OBSERVED_PRICE_CONTEXT_SCHEMA_VERSION
    restored = SearchResultsRequest.model_validate(payload)
    assert not ProgressiveContractValidator().validate(restored).violations
    assert (
        restored.search_context.model_dump(mode="json", by_alias=True)["imagePriceMask"]
        == context["imagePriceMask"]
    )
    del context["imagePriceMask"]
    assert (
        ProgressiveContractValidator()
        .validate(SearchResultsRequest.model_validate(payload))
        .http_conflict.code
        == "CONTEXT_SCHEMA_VERSION_MISMATCH"
    )


@pytest.mark.parametrize(
    "mask",
    [
        [1] * 17,
        ["true"] * 17,
        [True] * 16,
        [False] + [True] * 17,
        [True] * 17 + [False],
        [True] * 5 + [False] * 4 + [True] * 12,
        [True] * 3 + [False] * 3 + [True] * 14,
    ],
)
def test_invalid_observed_slots_are_rejected_before_scoring(mask):
    payload = _image_payload()
    payload["search_context"]["imagePriceMask"] = mask
    with pytest.raises(ValidationError): SearchResultsRequest.model_validate(payload)  # fmt: skip # noqa: E701


def test_image_checkpoint_keeps_native_dimensions_and_old_readers_detect_the_new_schema():
    payload = _image_payload()
    restored = SearchResultsRequest.model_validate(payload)
    assert restored.search_context.window_size == 12
    assert (
        restored.model_dump(mode="json", by_alias=True)["search_context"][
            "imagePriceChannels"
        ]
        == payload["search_context"]["imagePriceChannels"]
    )
    assert not ProgressiveContractValidator().validate(restored).violations
    del payload["search_context"]["imagePriceChannels"]
    missing = SearchResultsRequest.model_validate(payload)
    assert (
        ProgressiveContractValidator().validate(missing).http_conflict.code
        == "CONTEXT_SCHEMA_VERSION_MISMATCH"
    )
    payload["search_context"]["contextSchemaVersion"] = CONTEXT_SCHEMA_VERSION
    legacy = SearchResultsRequest.model_validate(payload)
    assert not ProgressiveContractValidator().validate(legacy).violations
    assert "imagePriceChannels" not in legacy.search_context.model_dump(by_alias=True)


@pytest.mark.parametrize(
    "field,invalid",
    [
        ("imagePriceChannels", [[0.5] * 17] * 3),
        ("imagePriceChannels", [[0.5] * 11] * 4),
        ("imagePriceChannels", [[0.5] * 513] * 4),
        ("imagePriceChannels", [[0.5] * n for n in (17, 17, 16, 17)]),
        ("imagePriceChannels", [[v] * 17 for v in (0.4, 0.2, 0.1, 0.6)]),
        ("imagePriceChannels", [[float("nan")] * 17] * 4),
        ("imagePriceChannels", [[1.1] * 17] * 4),
        ("querySource", "db_ohlcv"),
        ("searchPipelineVersion", "v1"),
    ],
)
def test_invalid_image_checkpoint_is_rejected_before_scoring(field, invalid):
    payload = _image_payload()
    payload["search_context"][field] = invalid
    with pytest.raises(ValidationError): SearchResultsRequest.model_validate(payload)  # fmt: skip # noqa: E701


def test_validator_exposes_same_feature_violation_to_http_and_domain() -> None:
    request = _valid_request()
    request = request.model_copy(
        update={
            "search_context": request.search_context.model_copy(
                update={"feature_version": "stale-feature"}
            )
        }
    )

    result = ProgressiveContractValidator().validate(request)

    assert result.domain_failure is not None
    assert result.domain_failure.code == "FEATURE_VERSION_MISMATCH"
    assert result.http_conflict is result.domain_failure


def test_validator_separates_http_hash_conflict_from_domain_invariants() -> None:
    request = _valid_request()
    request = request.model_copy(
        update={
            "request_id": "different-request",
            "search_options": request.search_options.model_copy(update={"top_k": 20}),
        }
    )

    result = ProgressiveContractValidator().validate(request)

    assert result.domain_failure is not None
    assert result.domain_failure.code == "REQUEST_ID_MISMATCH"
    assert result.http_conflict is not None
    assert result.http_conflict.code == "SEARCH_OPTIONS_MISMATCH"
