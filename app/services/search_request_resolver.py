from dataclasses import dataclass, replace

from app.core.monitoring import measure_stage
from app.domain.enums import DistanceMetric, SearchProfile, SearchStatus, WarningCode
from app.external_io import ProviderError, RepositoryError
from app.features.chart_image_validation import ChartImageKind, LocalChartImageValidator
from app.features.chart_metadata import ChartMetadataExtractor, ExtractedChartMetadata
from app.features.search_intent import SearchIntentResolver
from app.repositories.market_symbol import MarketSymbolRepository
from app.schemas.analysis import (
    AnalysisSearchRequest,
    AnalysisSearchResponse,
    WarningMessage,
)
from app.services.market_symbol_resolver import (
    MarketSymbolResolver,
    ResolvedMarketSymbol,
)


@dataclass(frozen=True)
class ResolvedSearchRequest:
    request: AnalysisSearchRequest
    metadata: ExtractedChartMetadata
    market_symbol: ResolvedMarketSymbol | None = None


class SearchRequestResolver:
    """Interprets one integrated/progressive input request before query preparation."""

    def __init__(
        self,
        *,
        metadata_extractor: ChartMetadataExtractor,
        search_intent_resolver: SearchIntentResolver,
        market_symbol_repository: MarketSymbolRepository,
        image_validator: LocalChartImageValidator | None = None,
    ) -> None:
        self.metadata_extractor = metadata_extractor
        self.image_validator = image_validator or LocalChartImageValidator()
        self.search_intent_resolver = search_intent_resolver
        self.market_symbol_resolver = MarketSymbolResolver(market_symbol_repository)

    def resolve(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> ResolvedSearchRequest | AnalysisSearchResponse:
        if image_bytes is not None:
            validation = self.image_validator.validate(image_bytes)
            if validation.kind != ChartImageKind.CANDLESTICK:
                return _image_validation_response(request, validation.kind)
        try:
            with measure_stage("metadata_extraction"):
                metadata = self.metadata_extractor.extract(
                    request=request,
                    image_bytes=image_bytes,
                    image_filename=image_filename,
                )
        except ProviderError:
            return _failure_response(request, WarningCode.METADATA_EXTRACTION_FAILED)

        if metadata.missing_fields and any(
            warning.code == WarningCode.METADATA_EXTRACTION_FAILED
            for warning in metadata.warnings
        ):
            return AnalysisSearchResponse(
                status=SearchStatus.FAILED,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                search_options=request.search_options,
                warnings=metadata.warnings,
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

        missing_fields = metadata.missing_fields
        if missing_fields and not image_bytes:
            return AnalysisSearchResponse(
                status=SearchStatus.NEEDS_CLARIFICATION,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                search_options=request.search_options,
                missing_fields=missing_fields,
                warnings=[
                    *metadata.warnings,
                    _warning(
                        WarningCode.MISSING_CHART_METADATA,
                        "required chart metadata is missing",
                    ),
                ],
            )

        validation_response = _validate_search_request(request, metadata)
        if validation_response is not None:
            validation_response.warnings = [
                *metadata.warnings,
                *validation_response.warnings,
            ]
            return validation_response

        market_symbol = None
        if metadata.symbol:
            source_market_type_hint = (
                query_market_type_hint(request)
                if (metadata.asset_class or "crypto").lower() == "crypto"
                else None
            )
            try:
                market_symbol = self.market_symbol_resolver.resolve(
                    metadata.symbol,
                    market_type_hint=source_market_type_hint,
                    exchange_hint=metadata.exchange,
                )
            except RepositoryError:
                return AnalysisSearchResponse(
                    status=SearchStatus.FAILED,
                    request_id=request.request_id,
                    search_profile=request.search_options.search_profile,
                    search_options=request.search_options,
                    warnings=[
                        *metadata.warnings,
                        _warning(WarningCode.MARKET_SYMBOL_LOOKUP_FAILED),
                    ],
                )
            metadata = replace(
                metadata,
                symbol=market_symbol.symbol,
                asset_class=metadata.asset_class or market_symbol.asset_class,
                instrument_type=metadata.instrument_type
                or market_symbol.instrument_type,
                exchange=market_symbol.exchange or metadata.exchange,
            )

        return ResolvedSearchRequest(
            request=request,
            metadata=metadata,
            market_symbol=market_symbol,
        )


def query_market_type_hint(request: AnalysisSearchRequest) -> str | None:
    market_types = request.search_options.filters.market_types
    return market_types[0].upper() if market_types else None


def _validate_search_request(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
) -> AnalysisSearchResponse | None:
    if request.search_options.search_profile is None:
        return AnalysisSearchResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            search_options=request.search_options,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "search_options.search_profile is required",
                )
            ],
        )

    if request.search_options.search_profile != SearchProfile.FIXED_WINDOW:
        return AnalysisSearchResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            search_profile=request.search_options.search_profile,
            search_options=request.search_options,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "only fixed_window search is enabled in MVP",
                )
            ],
        )

    if request.search_options.distance_metric != DistanceMetric.L2:
        return AnalysisSearchResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            search_profile=request.search_options.search_profile,
            search_options=request.search_options,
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
        return AnalysisSearchResponse(
            status=SearchStatus.INVALID_REQUEST,
            request_id=request.request_id,
            search_profile=request.search_options.search_profile,
            search_options=request.search_options,
            warnings=[
                _warning(
                    WarningCode.INVALID_SEARCH_OPTION,
                    "date_range.end_time must be after date_range.start_time",
                )
            ],
        )

    return None


def _failure_response(
    request: AnalysisSearchRequest,
    warning_code: WarningCode,
) -> AnalysisSearchResponse:
    return AnalysisSearchResponse(
        status=SearchStatus.FAILED,
        request_id=request.request_id,
        search_profile=request.search_options.search_profile,
        search_options=request.search_options,
        warnings=[_warning(warning_code)],
    )


def _warning(code: WarningCode, message: str | None = None) -> WarningMessage:
    return WarningMessage(code=code, message=message)


def _image_validation_response(
    request: AnalysisSearchRequest, kind: ChartImageKind
) -> AnalysisSearchResponse:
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
    return AnalysisSearchResponse(
        status=status,
        request_id=request.request_id,
        search_profile=request.search_options.search_profile,
        search_options=request.search_options,
        missing_fields=[] if kind == ChartImageKind.FAILED else ["image"],
        warnings=[WarningMessage(code=code, message=message)],
    )
