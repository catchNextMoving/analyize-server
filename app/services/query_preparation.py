from dataclasses import dataclass
from datetime import datetime, timedelta
from math import ceil

from app.domain.enums import QuerySourceType, SearchStatus, WarningCode
from app.domain.intervals import interval_duration
from app.domain.models import (
    SUPPORTED_WINDOW_SIZES,
    Candle,
    CandleFeaturePoint,
    WindowFeature,
)
from app.external_io import RepositoryError
from app.features.candle_window import (
    build_candle_window_feature,
    build_feature_point_window_feature,
    candle_feature_points,
    choose_window_size,
)
from app.features.chart_metadata import ExtractedChartMetadata
from app.features.chart_shape import ImageCandleExtractor, ImageShapeExtractor
from app.features.shape_quality import (
    IMAGE_FEATURE_EXTRACTION_FAILED_MESSAGE,
    LOW_IMAGE_QUALITY_MESSAGE,
    ImageShapeExtractionResult,
)
from app.repositories.market_data import MarketDataRepository
from app.schemas.analysis import (
    AnalysisSearchRequest,
    AnalysisSearchResponse,
    QuerySummary,
    WarningMessage,
)
from app.services.market_symbol_resolver import ResolvedMarketSymbol


@dataclass(frozen=True)
class PreparedQuery:
    candles: list[Candle]
    feature: WindowFeature
    source: QuerySourceType
    summary: QuerySummary
    warnings: list[WarningMessage]


@dataclass(frozen=True)
class DbCoverage:
    usable: bool
    warning: WarningMessage | None = None
    missing_tail_intervals: int = 0


class QueryPreparationService:
    """Selects and prepares the DB/image query source before candidate search."""

    def __init__(
        self,
        *,
        market_data: MarketDataRepository,
        image_candle_extractor: ImageCandleExtractor,
        image_shape_extractor: ImageShapeExtractor,
        db_min_coverage_ratio: float,
        db_start_tolerance_intervals: int,
    ) -> None:
        self.market_data = market_data
        self.image_candle_extractor = image_candle_extractor
        self.image_shape_extractor = image_shape_extractor
        self.db_min_coverage_ratio = db_min_coverage_ratio
        self.db_start_tolerance_intervals = db_start_tolerance_intervals

    def prepare(
        self,
        *,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
        market_symbol: ResolvedMarketSymbol | None,
        image_bytes: bytes | None,
    ) -> PreparedQuery | AnalysisSearchResponse:
        query_source = QuerySourceType.DB_OHLCV
        source_warnings = list(metadata.warnings)
        query_feature: WindowFeature | None = None
        query_candles: list[Candle] = []
        db_lookup_attempted = _can_use_db_ohlcv(metadata, market_symbol)
        if db_lookup_attempted:
            assert metadata.symbol is not None
            assert metadata.interval is not None
            assert metadata.date_range is not None
            try:
                query_candles = self.market_data.get_candles(
                    symbol=metadata.symbol,
                    interval=metadata.interval,
                    start_time=metadata.date_range.start_time,
                    end_time=metadata.date_range.end_time,
                    exchange=market_symbol.exchange if market_symbol else None,
                    market_type=market_symbol.market_type if market_symbol else None,
                )
            except RepositoryError:
                return AnalysisSearchResponse(
                    status=SearchStatus.FAILED,
                    request_id=request.request_id,
                    search_profile=request.search_options.search_profile,
                    search_options=request.search_options,
                    warnings=[_warning(WarningCode.MARKET_DATA_LOOKUP_FAILED)],
                )
        detected_candle_count = len(query_candles)

        if query_candles:
            assert metadata.interval is not None
            assert metadata.date_range is not None
            coverage = _db_coverage(
                candles=query_candles,
                requested_start=metadata.date_range.start_time,
                requested_end=metadata.date_range.end_time,
                interval=metadata.interval,
                min_coverage_ratio=self.db_min_coverage_ratio,
                start_tolerance_intervals=self.db_start_tolerance_intervals,
            )
            if coverage.warning is not None:
                source_warnings.append(coverage.warning)
            if coverage.usable and coverage.missing_tail_intervals > 0:
                patched_feature = self.patch_recent_tail_from_image(
                    metadata=metadata,
                    query_candles=query_candles,
                    image_bytes=image_bytes,
                    requested_window_size=request.search_options.window_size,
                    missing_tail_intervals=coverage.missing_tail_intervals,
                    source_warnings=source_warnings,
                )
                if patched_feature is not None:
                    query_feature = patched_feature
                    query_source = QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL
                    detected_candle_count = len(query_candles) + coverage.missing_tail_intervals
                else:
                    window_size = request.search_options.window_size or choose_window_size(
                        len(query_candles) + coverage.missing_tail_intervals
                    )
                    validation_response = _validate_window_size(request, window_size)
                    if validation_response is not None:
                        return validation_response
                    return AnalysisSearchResponse(
                        status=SearchStatus.NOT_FOUND,
                        request_id=request.request_id,
                        search_profile=request.search_options.search_profile,
                        query_source=QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL,
                        query=_query_summary(
                            request=request,
                            metadata=metadata,
                            detected_candle_count=(
                                len(query_candles) + coverage.missing_tail_intervals
                            ),
                            window_size=window_size,
                        ),
                        search_options=request.search_options,
                        warnings=source_warnings,
                    )
            elif not coverage.usable:
                query_candles = []
                detected_candle_count = 0

        if not query_candles:
            fallback = self.prepare_image_fallback(
                request=request,
                metadata=metadata,
                image_bytes=image_bytes,
                source_warnings=source_warnings,
                db_lookup_attempted=db_lookup_attempted,
            )
            if isinstance(fallback, AnalysisSearchResponse):
                return fallback
            query_candles, query_feature, detected_candle_count = fallback
            query_source = QuerySourceType.IMAGE_EXTRACTED

        if query_feature is None:
            window_size = request.search_options.window_size or choose_window_size(
                len(query_candles)
            )
            validation_response = _validate_window_size(request, window_size)
            if validation_response is not None:
                return validation_response
            query_feature = build_candle_window_feature(
                query_candles,
                window_size=window_size,
            )
        else:
            window_size = query_feature.window_size

        return PreparedQuery(
            candles=query_candles,
            feature=query_feature,
            source=query_source,
            summary=_query_summary(
                request,
                metadata,
                detected_candle_count,
                window_size,
            ),
            warnings=source_warnings,
        )

    def prepare_image_fallback(
        self,
        *,
        request: AnalysisSearchRequest,
        metadata: ExtractedChartMetadata,
        image_bytes: bytes | None,
        source_warnings: list[WarningMessage],
        db_lookup_attempted: bool,
    ) -> tuple[list[Candle], WindowFeature | None, int] | AnalysisSearchResponse:
        requested_window_size = request.search_options.window_size
        if db_lookup_attempted:
            if not any(
                warning.code
                in {
                    WarningCode.DB_OHLCV_PARTIAL_COVERAGE,
                    WarningCode.DB_OHLCV_RECENT_LAG,
                }
                for warning in source_warnings
            ):
                source_warnings.append(
                    _warning(
                        WarningCode.DB_OHLCV_NOT_FOUND,
                        "db_ohlcv source returned no candles",
                    )
                )
            source_warnings.append(
                _warning(
                    WarningCode.IMAGE_EXTRACTED_FALLBACK,
                    "using image-extracted candle fallback",
                )
            )
        shape_result = self.image_shape_extractor.extract_shape_points(
            metadata=metadata,
            image_bytes=image_bytes,
            target_window_size=requested_window_size,
        )
        source_warnings.extend(shape_result.warnings)
        if shape_result.points and not shape_result.is_usable:
            if not any(
                warning.code == WarningCode.LOW_IMAGE_QUALITY
                for warning in source_warnings
            ):
                source_warnings.append(
                    _warning(WarningCode.LOW_IMAGE_QUALITY, LOW_IMAGE_QUALITY_MESSAGE)
                )
            return AnalysisSearchResponse(
                status=SearchStatus.NEEDS_CLARIFICATION,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                query_source=QuerySourceType.IMAGE_EXTRACTED,
                search_options=request.search_options,
                missing_fields=["image"],
                warnings=source_warnings,
            )
        if shape_result.points:
            detected_candle_count = (
                shape_result.quality.candle_count_estimate or len(shape_result.points)
            )
            window_size = requested_window_size or len(shape_result.points)
            validation_response = _validate_window_size(request, window_size)
            if validation_response is not None:
                return validation_response
            return (
                [],
                build_feature_point_window_feature(
                    shape_result.points,
                    window_size=window_size,
                ),
                detected_candle_count,
            )

        fallback_window_size = requested_window_size or _fallback_window_size_from_shape_result(
            shape_result
        )
        query_candles = (
            self.image_candle_extractor.extract_candles(
                metadata=metadata,
                image_bytes=image_bytes,
                target_window_size=fallback_window_size,
            )
            if fallback_window_size is not None
            else []
        )
        if not query_candles:
            return AnalysisSearchResponse(
                status=SearchStatus.NEEDS_CLARIFICATION,
                request_id=request.request_id,
                search_profile=request.search_options.search_profile,
                query_source=QuerySourceType.IMAGE_EXTRACTED,
                search_options=request.search_options,
                missing_fields=["image"],
                warnings=_image_extraction_failure_warnings(source_warnings),
            )
        return query_candles, None, len(query_candles)

    def patch_recent_tail_from_image(
        self,
        *,
        metadata: ExtractedChartMetadata,
        query_candles: list[Candle],
        image_bytes: bytes | None,
        requested_window_size: int | None,
        missing_tail_intervals: int,
        source_warnings: list[WarningMessage],
    ) -> WindowFeature | None:
        if missing_tail_intervals <= 0:
            return None
        target_window_size = requested_window_size or choose_window_size(
            len(query_candles) + missing_tail_intervals
        )
        shape_result = self.image_shape_extractor.extract_shape_points(
            metadata=metadata,
            image_bytes=image_bytes,
            target_window_size=target_window_size,
        )
        if shape_result.warnings:
            source_warnings.extend(shape_result.warnings)
        if shape_result.points and not shape_result.is_usable:
            source_warnings.append(
                _warning(
                    WarningCode.IMAGE_TAIL_PATCH_FAILED,
                    "image tail patch skipped because image quality is too low",
                )
            )
            return None
        required_image_points = missing_tail_intervals + 1
        if len(shape_result.points) < required_image_points:
            source_warnings.append(
                _warning(
                    WarningCode.IMAGE_TAIL_PATCH_FAILED,
                    (
                        f"image tail patch requires {required_image_points} points "
                        "including the join predecessor "
                        f"but got {len(shape_result.points)}"
                    ),
                )
            )
            return None

        db_points = candle_feature_points(query_candles)
        image_tail_points = _aligned_image_tail_points(
            db_points=db_points,
            image_points=shape_result.points,
            missing_tail_intervals=missing_tail_intervals,
        )
        combined_points = [*db_points, *image_tail_points]
        source_warnings.append(
            _warning(
                WarningCode.IMAGE_TAIL_PATCHED,
                (
                    f"patched {missing_tail_intervals} recent missing intervals "
                    "from image-extracted candle structure"
                ),
            )
        )
        return build_feature_point_window_feature(
            combined_points,
            window_size=target_window_size,
        )


def _image_extraction_failure_warnings(
    warnings: list[WarningMessage],
) -> list[WarningMessage]:
    normalized = [
        warning
        for warning in warnings
        if warning.code != WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED
    ]
    normalized.append(
        _warning(
            WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED,
            IMAGE_FEATURE_EXTRACTION_FAILED_MESSAGE,
        )
    )
    return normalized


def _can_use_db_ohlcv(
    metadata: ExtractedChartMetadata,
    market_symbol: ResolvedMarketSymbol | None,
) -> bool:
    return bool(
        metadata.symbol
        and metadata.interval is not None
        and metadata.date_range is not None
        and market_symbol is not None
        and market_symbol.asset_class == "crypto"
    )


def _db_coverage(
    *,
    candles: list[Candle],
    requested_start: datetime,
    requested_end: datetime,
    interval,
    min_coverage_ratio: float,
    start_tolerance_intervals: int,
) -> DbCoverage:
    if not candles:
        return DbCoverage(usable=False)

    duration = interval_duration(interval)
    expected_count = max(1, int((requested_end - requested_start) / duration))
    actual_count = len(candles)
    coverage_ratio = actual_count / expected_count
    first_open = candles[0].open_time
    last_close = candles[-1].close_time
    start_gap = max(timedelta(0), first_open - requested_start)
    last_covered_until = max(last_close, candles[-1].open_time + duration)
    end_gap = max(timedelta(0), requested_end - last_covered_until)
    start_tolerance = duration * start_tolerance_intervals
    missing_tail_intervals = (
        ceil(end_gap / duration) if end_gap > timedelta(0) else 0
    )

    if start_gap > start_tolerance or coverage_ratio < min_coverage_ratio:
        return DbCoverage(
            usable=False,
            missing_tail_intervals=missing_tail_intervals,
            warning=_warning(
                WarningCode.DB_OHLCV_PARTIAL_COVERAGE,
                (
                    "db_ohlcv coverage is insufficient: "
                    f"actual={actual_count}, expected~={expected_count}, "
                    f"coverage={coverage_ratio:.2f}, start_gap={start_gap}, "
                    f"end_gap={end_gap}"
                ),
            ),
        )

    if end_gap > timedelta(0):
        return DbCoverage(
            usable=True,
            missing_tail_intervals=max(1, missing_tail_intervals),
            warning=_warning(
                WarningCode.DB_OHLCV_RECENT_LAG,
                f"db_ohlcv coverage is sufficient but tail data is missing: end_gap={end_gap}",
            ),
        )

    return DbCoverage(usable=True)


def _aligned_image_tail_points(
    *,
    db_points: list[CandleFeaturePoint],
    image_points: list[CandleFeaturePoint],
    missing_tail_intervals: int,
) -> list[CandleFeaturePoint]:
    tail_start = len(image_points) - missing_tail_intervals
    image_bridge = image_points[tail_start - 1]
    image_tail = image_points[-missing_tail_intervals:]
    db_min = min(point.price_level for point in db_points)
    db_max = max(point.price_level for point in db_points)
    image_min = min(point.price_level for point in image_points)
    image_max = max(point.price_level for point in image_points)
    db_price_range = db_max - db_min
    image_price_range = image_max - image_min
    price_scale = (
        db_price_range / image_price_range
        if db_price_range > 0 and image_price_range > 0
        else 0.0
    )
    db_join_price = db_points[-1].price_level

    aligned: list[CandleFeaturePoint] = []
    for point in image_tail:
        price_level = db_join_price + (
            point.price_level - image_bridge.price_level
        ) * price_scale
        aligned.append(
            CandleFeaturePoint(
                price_level=price_level,
                signed_body_ratio=point.signed_body_ratio,
                upper_wick_ratio=point.upper_wick_ratio,
                lower_wick_ratio=point.lower_wick_ratio,
                volume_ratio=point.volume_ratio,
            )
        )
    return aligned


def _validate_window_size(
    request: AnalysisSearchRequest,
    window_size: int,
) -> AnalysisSearchResponse | None:
    if window_size in SUPPORTED_WINDOW_SIZES:
        return None
    return AnalysisSearchResponse(
        status=SearchStatus.INVALID_REQUEST,
        request_id=request.request_id,
        search_profile=request.search_options.search_profile,
        search_options=request.search_options,
        warnings=[
            _warning(
                WarningCode.INVALID_SEARCH_OPTION,
                f"unsupported window_size: {window_size}",
            )
        ],
    )


def _query_summary(
    request: AnalysisSearchRequest,
    metadata: ExtractedChartMetadata,
    detected_candle_count: int,
    window_size: int,
) -> QuerySummary:
    assert request.search_options.search_profile is not None
    return QuerySummary(
        symbol=metadata.symbol,
        interval=metadata.interval,
        range_start=metadata.date_range.start_time if metadata.date_range else None,
        range_end=metadata.date_range.end_time if metadata.date_range else None,
        detected_candle_count=detected_candle_count,
        search_profile=request.search_options.search_profile,
        window_size=window_size,
        distance_metric=request.search_options.distance_metric,
    )


def _fallback_window_size_from_shape_result(
    shape_result: ImageShapeExtractionResult,
) -> int | None:
    if shape_result.quality.candle_count_estimate is not None:
        return choose_window_size(shape_result.quality.candle_count_estimate)
    return None


def _warning(code: WarningCode, message: str | None = None) -> WarningMessage:
    return WarningMessage(code=code, message=message)
