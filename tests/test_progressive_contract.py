from app.core.canonical import canonical_json_hash
from app.domain.models import CONTEXT_SCHEMA_VERSION, FEATURE_VERSION
from app.schemas.analysis import (
    EffectiveSearchOptionRequest,
    InputPattern,
    SearchContext,
    SearchResultsRequest,
)
from app.services.progressive_contract import ProgressiveContractValidator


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
    result = ProgressiveContractValidator().validate(
        _valid_request(),
        enforce_v2_contract=True,
    )

    assert result.violations == ()
    assert result.domain_failure is None
    assert result.http_conflict is None


def test_validator_exposes_same_feature_violation_to_http_and_domain() -> None:
    request = _valid_request()
    request = request.model_copy(
        update={
            "search_context": request.search_context.model_copy(
                update={"feature_version": "stale-feature"}
            )
        }
    )

    result = ProgressiveContractValidator().validate(
        request,
        enforce_v2_contract=True,
    )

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

    result = ProgressiveContractValidator().validate(
        request,
        enforce_v2_contract=True,
    )

    assert result.domain_failure is not None
    assert result.domain_failure.code == "REQUEST_ID_MISMATCH"
    assert result.http_conflict is not None
    assert result.http_conflict.code == "SEARCH_OPTIONS_MISMATCH"
