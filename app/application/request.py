from dataclasses import dataclass, field, replace

from app.application.clarification import (
    metadata_clarification_fields,
    with_missing_chart_metadata_warning,
)
from app.application.search_options import integrated_scope_missing_fields
from app.chart_interpretation.image.chart_image_validation import (
    ChartImageKind,
    LocalChartImageValidator,
)
from app.chart_interpretation.metadata.chart_metadata import ChartMetadataExtractor
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.contracts.search import (
    AnalysisSearchRequest,
    WarningMessage,
)
from app.core.monitoring import measure_stage
from app.market_data.models import ResolvedMarketSymbol
from app.market_data.resolver import MarketSymbolResolver
from app.search_intent.options import known_instrument_type, normalize_asset_class
from app.search_intent.resolution import SearchIntentResolver
from app.shared.enums import (
    DistanceMetric,
    MissingFieldCode,
    SearchProfile,
    SearchStatus,
    WarningCode,
)
from app.shared.external_io import ProviderError, RepositoryError


@dataclass(frozen=True)
class ResolvedSearchRequest:
    request: AnalysisSearchRequest
    metadata: ExtractedChartMetadata
    market_symbol: ResolvedMarketSymbol | None = None


@dataclass
class RequestResolutionFailure:
    request: AnalysisSearchRequest
    status: SearchStatus
    warnings: list[WarningMessage] = field(default_factory=list)
    missing_fields: list[MissingFieldCode] = field(default_factory=list)


class SearchRequestResolver:
    """Interprets one integrated/progressive input request before query preparation."""

    def __init__(
        self,
        *,
        metadata_extractor: ChartMetadataExtractor,
        search_intent_resolver: SearchIntentResolver,
        market_symbol_resolver: MarketSymbolResolver,
        image_validator: LocalChartImageValidator,
    ) -> None:
        self.metadata_extractor = metadata_extractor
        self.image_validator = image_validator
        self.search_intent_resolver = search_intent_resolver
        self.market_symbol_resolver = market_symbol_resolver

    def resolve(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> ResolvedSearchRequest | RequestResolutionFailure:
        if image_bytes is not None:
            validation = self.image_validator.validate(image_bytes)
            if validation.kind != ChartImageKind.CANDLESTICK:
                return _image_validation_failure(request, validation.kind)
        try:
            with measure_stage("metadata_extraction"):
                metadata = self.metadata_extractor.extract(
                    request=request,
                    image_bytes=image_bytes,
                    image_filename=image_filename,
                )
        except ProviderError:
            return _provider_failure(request, WarningCode.METADATA_EXTRACTION_FAILED)

        if metadata.missing_fields and any(
            warning.code == WarningCode.METADATA_EXTRACTION_FAILED
            for warning in metadata.warnings
        ):
            return RequestResolutionFailure(
                request=request, status=SearchStatus.FAILED, warnings=metadata.warnings
            )

        if image_bytes is not None and not metadata.image_metadata_visible:
            return _image_validation_failure(
                request, ChartImageKind.REPLACEMENT_REQUIRED
            )
        with measure_stage("intent_resolution"):
            intent_resolution = self.search_intent_resolver.resolve(request, metadata)
        request = intent_resolution.request
        metadata = intent_resolution.metadata
        if intent_resolution.warnings:
            metadata = replace(
                metadata,
                warnings=[*metadata.warnings, *intent_resolution.warnings],
            )

        metadata_missing_fields = metadata.missing_fields
        if metadata_missing_fields and not image_bytes:
            return RequestResolutionFailure(
                request=request,
                status=SearchStatus.NEEDS_CLARIFICATION,
                missing_fields=metadata_clarification_fields(metadata),
                warnings=with_missing_chart_metadata_warning(metadata.warnings),
            )

        validation_failure = _validate_search_request(request, metadata)
        if validation_failure is not None:
            validation_failure.warnings = [
                *metadata.warnings,
                *validation_failure.warnings,
            ]
            return validation_failure

        market_symbol = None
        if metadata.symbol:
            try:
                market_symbol = self._resolve_market_symbol(
                    request, metadata, image_bytes is not None
                )
            except RepositoryError:
                return RequestResolutionFailure(
                    request=request,
                    status=SearchStatus.FAILED,
                    warnings=[
                        *metadata.warnings,
                        _warning(WarningCode.MARKET_SYMBOL_LOOKUP_FAILED),
                    ],
                )
        if market_symbol:
            metadata = replace(
                metadata,
                symbol=market_symbol.symbol,
                asset_class=metadata.asset_class or market_symbol.asset_class,
                instrument_type=metadata.instrument_type
                or market_symbol.instrument_type,
                exchange=market_symbol.exchange or metadata.exchange,
            )

        scope_failure = _validate_scope_requirements(request, metadata)
        if scope_failure is not None:
            return scope_failure
        return ResolvedSearchRequest(
            request=request,
            metadata=metadata,
            market_symbol=market_symbol,
        )

    def _resolve_market_symbol(
        self,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
        has_image: bool,
    ) -> ResolvedMarketSymbol | None:
        assert metadata.symbol is not None
        market_hint = (
            query_market_type_hint(request)
            if (metadata.asset_class or "crypto").lower() == "crypto"
            else None
        )
        if has_image and metadata.exchange:
            return self.market_symbol_resolver.resolve_image_listing(
                metadata.symbol, metadata.exchange, market_hint
            )
        if has_image and not (
            request.symbol or (request.source_chart and request.source_chart.symbol)
        ):
            # Candidate filters cannot identify the source of an unlabeled pair.
            uncertain = {field.strip().lower() for field in metadata.uncertain_fields}
            asset_class = normalize_asset_class(metadata.asset_class)
            if "symbol" in uncertain or asset_class not in (None, "crypto"): return None  # fmt: skip # noqa: E701
            return self.market_symbol_resolver.resolve_unique_image_listing(
                metadata.symbol,
                instrument_type=None
                if "instrument_type" in uncertain
                else known_instrument_type(metadata.instrument_type),
                product_form=None
                if "product_form" in uncertain
                else metadata.product_form,
            )
        return self.market_symbol_resolver.resolve(
            metadata.symbol,
            market_type_hint=market_hint,
            exchange_hint=metadata.exchange,
        )


def query_market_type_hint(request: AnalysisSearchRequest) -> str | None:
    market_types = request.search_options.filters.market_types
    return market_types[0].upper() if market_types else None


def _validate_search_request(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
) -> RequestResolutionFailure | None:
    if request.search_options.search_profile is None:
        return RequestResolutionFailure(
            request=request,
            status=SearchStatus.INVALID_REQUEST,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "search_options.search_profile is required",
                )
            ],
        )

    if request.search_options.search_profile != SearchProfile.FIXED_WINDOW:
        return RequestResolutionFailure(
            request=request,
            status=SearchStatus.INVALID_REQUEST,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "only fixed_window search is enabled in MVP",
                )
            ],
        )

    if request.search_options.distance_metric != DistanceMetric.L2:
        return RequestResolutionFailure(
            request=request,
            status=SearchStatus.INVALID_REQUEST,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "distance_metric=cosine is reserved for future experiments; only l2 is currently supported",
                )
            ],
        )

    if (
        metadata.date_range
        and metadata.date_range.end_time <= metadata.date_range.start_time
    ):
        return RequestResolutionFailure(
            request=request,
            status=SearchStatus.INVALID_REQUEST,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "date_range.end_time must be after date_range.start_time",
                )
            ],
        )

    return None


def _provider_failure(
    request: AnalysisSearchRequest,
    warning_code: WarningCode,
) -> RequestResolutionFailure:
    return RequestResolutionFailure(
        request=request, status=SearchStatus.FAILED, warnings=[_warning(warning_code)]
    )


def _warning(code: WarningCode, message: str | None = None) -> WarningMessage:
    return WarningMessage(code=code, message=message)


def _image_validation_failure(
    request: AnalysisSearchRequest, kind: ChartImageKind
) -> RequestResolutionFailure:
    codes = {
        ChartImageKind.REPLACEMENT_REQUIRED: (
            WarningCode.IMAGE_REPLACEMENT_REQUIRED,
            "차트정보를 인식할 수 없습니다. 다른 이미지를 첨부해 주세요.",
        ),
        ChartImageKind.UNREADABLE: (
            WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED,
            "이미지 파일을 읽을 수 없습니다. 이미지를 다시 첨부해 주세요.",
        ),
        ChartImageKind.FAILED: (
            WarningCode.IMAGE_VALIDATION_FAILED,
            "이미지 검증 중 오류가 발생했습니다. 잠시 후 다시 시도해 주세요.",
        ),
    }
    code, message = codes[kind]
    status = (
        SearchStatus.FAILED
        if kind == ChartImageKind.FAILED
        else SearchStatus.NEEDS_CLARIFICATION
    )
    return RequestResolutionFailure(
        request=request,
        status=status,
        missing_fields=(
            [] if kind == ChartImageKind.FAILED else [MissingFieldCode.IMAGE]
        ),
        warnings=[WarningMessage(code=code, message=message)],
    )


def _validate_scope_requirements(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
) -> RequestResolutionFailure | None:
    missing_fields = integrated_scope_missing_fields(request, metadata)

    if not missing_fields:
        return None

    return RequestResolutionFailure(
        status=SearchStatus.NEEDS_CLARIFICATION,
        request=request,
        missing_fields=missing_fields,
        warnings=with_missing_chart_metadata_warning(metadata.warnings),
    )
