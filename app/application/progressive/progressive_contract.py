from dataclasses import dataclass

from app.candle_features.models import (
    FEATURE_VERSION,
    PER_CANDLE_FEATURE_COUNT,
    SUPPORTED_WINDOW_SIZES,
)
from app.contracts.search import SearchResultsRequest
from app.contracts.versions import price_context_schema
from app.core.canonical import canonical_json_hash
from app.shared.enums import DistanceMetric, SearchProfile, SearchStatus, WarningCode


@dataclass(frozen=True)
class ProgressiveContractViolation:
    code: str
    message: str
    status: SearchStatus = SearchStatus.INVALID_REQUEST
    warning_code: WarningCode = WarningCode.INVALID_SEARCH_OPTION
    http_conflict: bool = False


@dataclass(frozen=True)
class ProgressiveContractValidation:
    violations: tuple[ProgressiveContractViolation, ...] = ()

    @property
    def domain_failure(self) -> ProgressiveContractViolation | None:
        return self.violations[0] if self.violations else None

    @property
    def http_conflict(self) -> ProgressiveContractViolation | None:
        return next(
            (violation for violation in self.violations if violation.http_conflict),
            None,
        )


class ProgressiveContractValidator:
    """Validate process-independent progressive search invariants once."""

    def validate(
        self,
        request: SearchResultsRequest,
    ) -> ProgressiveContractValidation:
        violations = [
            *_option_violations(request),
            *_context_violations(request),
            *_feature_violations(request),
            *_checkpoint_violations(request),
        ]
        return ProgressiveContractValidation(tuple(violations))


def _option_violations(
    request: SearchResultsRequest,
) -> list[ProgressiveContractViolation]:
    options = request.search_options
    violations: list[ProgressiveContractViolation] = []
    if options.search_profile is None:
        violations.append(
            _violation(
                "SEARCH_PROFILE_REQUIRED",
                "search_options.search_profile is required",
            )
        )
    elif options.search_profile != SearchProfile.FIXED_WINDOW:
        violations.append(
            _violation(
                "SEARCH_PROFILE_UNSUPPORTED",
                "only fixed_window search is enabled in MVP",
            )
        )
    if options.distance_metric != DistanceMetric.L2:
        violations.append(
            _violation(
                "DISTANCE_METRIC_UNSUPPORTED",
                (
                    "distance_metric=cosine is reserved for future experiments; "
                    "only l2 is currently supported"
                ),
            )
        )
    return violations


def _context_violations(
    request: SearchResultsRequest,
) -> list[ProgressiveContractViolation]:
    context = request.search_context
    options = request.search_options
    violations: list[ProgressiveContractViolation] = []

    if context.request_id != request.request_id:
        violations.append(
            _violation(
                "REQUEST_ID_MISMATCH",
                "request_id must match search_context.request_id",
            )
        )
    if context.search_pipeline_version != request.search_pipeline_version:
        violations.append(
            _violation(
                "SEARCH_PIPELINE_VERSION_MISMATCH",
                (
                    "search_pipeline_version must match "
                    "search_context.searchPipelineVersion"
                ),
                http_conflict=True,
            )
        )
    if context.search_profile != options.search_profile:
        violations.append(
            _violation(
                "SEARCH_PROFILE_MISMATCH",
                (
                    "search_options.search_profile must match "
                    "search_context.searchProfile"
                ),
            )
        )
    if context.distance_metric != options.distance_metric:
        violations.append(
            _violation(
                "DISTANCE_METRIC_MISMATCH",
                (
                    "search_options.distance_metric must match "
                    "search_context.distanceMetric"
                ),
            )
        )
    if context.feature_version != FEATURE_VERSION:
        violations.append(
            _violation(
                "FEATURE_VERSION_MISMATCH",
                (
                    "search_context.featureVersion is incompatible with "
                    "the current search feature: "
                    f"expected={FEATURE_VERSION}, "
                    f"actual={context.feature_version}"
                ),
                http_conflict=True,
            )
        )
    if options.window_size != context.window_size:
        violations.append(
            _violation(
                "WINDOW_SIZE_MISMATCH",
                ("search_options.window_size must match search_context.windowSize"),
            )
        )
    if context.window_size not in SUPPORTED_WINDOW_SIZES:
        violations.append(
            _violation(
                "WINDOW_SIZE_UNSUPPORTED",
                f"unsupported window_size: {context.window_size}",
            )
        )
    return violations


def _feature_violations(
    request: SearchResultsRequest,
) -> list[ProgressiveContractViolation]:
    context = request.search_context
    if not context.feature_vector:
        return [
            _violation(
                "FEATURE_VECTOR_MISSING",
                "search_context has no feature_vector",
                status=SearchStatus.NOT_FOUND,
                warning_code=WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED,
            )
        ]

    expected_dimension = context.window_size * PER_CANDLE_FEATURE_COUNT
    if len(context.feature_vector) != expected_dimension:
        return [
            _violation(
                "FEATURE_VECTOR_DIMENSION_MISMATCH",
                (
                    "search_context.feature_vector dimension mismatch: "
                    f"expected={expected_dimension}, "
                    f"actual={len(context.feature_vector)}"
                ),
            )
        ]
    return []


def _checkpoint_violations(
    request: SearchResultsRequest,
) -> list[ProgressiveContractViolation]:
    context = request.search_context
    options = request.search_options
    violations: list[ProgressiveContractViolation] = []

    expected = price_context_schema(context)
    if context.context_schema_version != expected:
        violations.append(
            _violation(
                "CONTEXT_SCHEMA_VERSION_MISMATCH",
                (
                    "Unsupported context schema version: "
                    f"expected={expected}, "
                    f"actual={context.context_schema_version}"
                ),
                http_conflict=True,
            )
        )
    actual_hash = canonical_json_hash(options.model_dump(mode="json", by_alias=True))
    if (
        not context.effective_search_options_hash
        or context.effective_search_options_hash != actual_hash
    ):
        violations.append(
            _violation(
                "SEARCH_OPTIONS_MISMATCH",
                (
                    "search_options do not match the effective options "
                    "stored in search_context."
                ),
                http_conflict=True,
            )
        )
    return violations


def _violation(
    code: str,
    message: str,
    *,
    status: SearchStatus = SearchStatus.INVALID_REQUEST,
    warning_code: WarningCode = WarningCode.INVALID_SEARCH_OPTION,
    http_conflict: bool = False,
) -> ProgressiveContractViolation:
    return ProgressiveContractViolation(
        code=code,
        message=message,
        status=status,
        warning_code=warning_code,
        http_conflict=http_conflict,
    )


__all__ = [
    "ProgressiveContractValidation",
    "ProgressiveContractValidator",
    "ProgressiveContractViolation",
]
