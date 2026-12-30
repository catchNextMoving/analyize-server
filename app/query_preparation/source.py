from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise
from math import ceil

from app.candle_features.encoding import choose_window_size
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.chart_interpretation.shape.chart_shape import ImageShapeExtractor
from app.chart_interpretation.shape.shape_quality import (
    IMAGE_FEATURE_EXTRACTION_FAILED_MESSAGE,
    LOW_IMAGE_QUALITY_MESSAGE,
)
from app.contracts.search import WarningMessage
from app.market_data.intervals import interval_duration
from app.market_data.models import Candle, ResolvedMarketSymbol
from app.market_data.ports import MarketDataRepository
from app.query_preparation.models import PreparationFailure, ResolvedQuerySource
from app.shared.enums import (
    MissingFieldCode,
    QuerySourceType,
    SearchStatus,
    WarningCode,
)
from app.shared.external_io import RepositoryError


@dataclass(frozen=True)
class DbCoverage:
    usable: bool
    warning: WarningMessage | None = None
    missing_tail_intervals: int = 0
    interval_offsets: tuple[int, ...] = ()
    detected_candle_count: int = 0


class QuerySourceResolver:
    """Resolve authoritative DB, hybrid-tail, or image-only query input."""

    def __init__(
        self,
        *,
        market_data: MarketDataRepository,
        image_shape_extractor: ImageShapeExtractor,
        db_min_coverage_ratio: float,
        db_start_tolerance_intervals: int,
    ) -> None:
        self.market_data = market_data
        self.image_shape_extractor = image_shape_extractor
        self.db_min_coverage_ratio = db_min_coverage_ratio
        self.db_start_tolerance_intervals = db_start_tolerance_intervals

    def resolve(
        self,
        *,
        metadata: ExtractedChartMetadata,
        market_symbol: ResolvedMarketSymbol | None,
        image_bytes: bytes | None,
    ) -> ResolvedQuerySource | PreparationFailure:
        warnings = list(metadata.warnings)
        db_lookup_attempted = _can_use_db_ohlcv(metadata, market_symbol)
        if db_lookup_attempted:
            database_source = self._resolve_database_source(
                metadata=metadata,
                market_symbol=market_symbol,
                image_bytes=image_bytes,
                warnings=warnings,
            )
            if database_source is not None:
                return database_source
        return self._resolve_image_source(
            metadata=metadata,
            image_bytes=image_bytes,
            warnings=warnings,
            db_lookup_attempted=db_lookup_attempted,
        )

    def _resolve_database_source(
        self,
        *,
        metadata: ExtractedChartMetadata,
        market_symbol: ResolvedMarketSymbol | None,
        image_bytes: bytes | None,
        warnings: list[WarningMessage],
    ) -> ResolvedQuerySource | PreparationFailure | None:
        assert metadata.symbol is not None
        assert metadata.interval is not None
        assert metadata.date_range is not None
        try:
            candles = self.market_data.get_candles(
                symbol=metadata.symbol,
                interval=metadata.interval,
                start_time=metadata.date_range.start_time,
                end_time=metadata.date_range.end_time,
                exchange=market_symbol.exchange if market_symbol else None,
                market_type=market_symbol.market_type if market_symbol else None,
            )
        except RepositoryError:
            return PreparationFailure(
                status=SearchStatus.FAILED,
                warnings=(_warning(WarningCode.MARKET_DATA_LOOKUP_FAILED),),
            )
        if not candles:
            return None

        coverage = _db_coverage(
            candles=candles,
            requested_start=metadata.date_range.start_time,
            requested_end=metadata.date_range.end_time,
            interval=metadata.interval,
            min_coverage_ratio=self.db_min_coverage_ratio,
            start_tolerance_intervals=self.db_start_tolerance_intervals,
        )
        if coverage.warning is not None:
            warnings.append(coverage.warning)
        if not coverage.usable:
            return None
        if coverage.missing_tail_intervals <= 0:
            return ResolvedQuerySource(
                source=QuerySourceType.DB_OHLCV,
                candles=candles,
                image_points=[],
                detected_candle_count=coverage.detected_candle_count,
                interval_offsets=coverage.interval_offsets,
                missing_tail_intervals=0,
                image_quality_score=1.0,
                warnings=warnings,
            )
        return self._resolve_hybrid_tail(
            metadata=metadata,
            candles=candles,
            image_bytes=image_bytes,
            coverage=coverage,
            warnings=warnings,
        )

    def _resolve_hybrid_tail(
        self,
        *,
        metadata: ExtractedChartMetadata,
        candles: list[Candle],
        image_bytes: bytes | None,
        coverage: DbCoverage,
        warnings: list[WarningMessage],
    ) -> ResolvedQuerySource | PreparationFailure:
        missing_tail_intervals = coverage.missing_tail_intervals
        detected_candle_count = coverage.detected_candle_count
        window_size = choose_window_size(detected_candle_count)
        shape_result = self.image_shape_extractor.extract_shape_points(
            metadata=metadata,
            image_bytes=image_bytes,
            target_window_size=window_size,
        )
        warnings.extend(shape_result.warnings)
        if shape_result.points and not shape_result.is_usable:
            warnings.append(
                _warning(
                    WarningCode.IMAGE_TAIL_PATCH_FAILED,
                    "image tail patch skipped because image quality is too low",
                )
            )
            return _tail_failure(
                detected_candle_count,
                window_size,
                warnings,
            )

        required_points = missing_tail_intervals + 1
        if len(shape_result.points) < required_points:
            warnings.append(
                _warning(
                    WarningCode.IMAGE_TAIL_PATCH_FAILED,
                    (
                        f"image tail patch requires {required_points} points "
                        "including the join predecessor "
                        f"but got {len(shape_result.points)}"
                    ),
                )
            )
            return _tail_failure(
                detected_candle_count,
                window_size,
                warnings,
            )
        return ResolvedQuerySource(
            source=QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL,
            candles=candles,
            image_points=list(shape_result.points),
            detected_candle_count=detected_candle_count,
            interval_offsets=coverage.interval_offsets,
            missing_tail_intervals=missing_tail_intervals,
            image_quality_score=shape_result.quality.quality_score,
            warnings=warnings,
        )

    def _resolve_image_source(
        self,
        *,
        metadata: ExtractedChartMetadata,
        image_bytes: bytes | None,
        warnings: list[WarningMessage],
        db_lookup_attempted: bool,
    ) -> ResolvedQuerySource | PreparationFailure:
        if db_lookup_attempted:
            if not any(
                warning.code
                in {
                    WarningCode.DB_OHLCV_PARTIAL_COVERAGE,
                    WarningCode.DB_OHLCV_RECENT_LAG,
                }
                for warning in warnings
            ):
                warnings.append(
                    _warning(
                        WarningCode.DB_OHLCV_NOT_FOUND,
                        "db_ohlcv source returned no candles",
                    )
                )
            warnings.append(
                _warning(
                    WarningCode.IMAGE_EXTRACTED_FALLBACK,
                    "using image-extracted candle fallback",
                )
            )

        shape_result = self.image_shape_extractor.extract_shape_points(
            metadata=metadata,
            image_bytes=image_bytes,
            target_window_size=None,
        )
        warnings.extend(shape_result.warnings)
        if shape_result.points and not shape_result.is_usable:
            if not any(
                warning.code == WarningCode.LOW_IMAGE_QUALITY for warning in warnings
            ):
                warnings.append(
                    _warning(
                        WarningCode.LOW_IMAGE_QUALITY,
                        LOW_IMAGE_QUALITY_MESSAGE,
                    )
                )
            return PreparationFailure(
                status=SearchStatus.NEEDS_CLARIFICATION,
                query_source=QuerySourceType.IMAGE_EXTRACTED,
                missing_fields=(MissingFieldCode.IMAGE,),
                warnings=tuple(warnings),
            )
        if not shape_result.points:
            return PreparationFailure(
                status=SearchStatus.NEEDS_CLARIFICATION,
                query_source=QuerySourceType.IMAGE_EXTRACTED,
                missing_fields=(MissingFieldCode.IMAGE,),
                warnings=tuple(_image_extraction_failure_warnings(warnings)),
            )
        detected_candle_count = shape_result.quality.candle_count_estimate or len(
            shape_result.points
        )
        return ResolvedQuerySource(
            source=QuerySourceType.IMAGE_EXTRACTED,
            candles=[],
            image_points=list(shape_result.points),
            detected_candle_count=detected_candle_count,
            missing_tail_intervals=0,
            image_quality_score=shape_result.quality.quality_score,
            warnings=warnings,
        )


def _tail_failure(
    detected_candle_count: int,
    window_size: int,
    warnings: list[WarningMessage],
) -> PreparationFailure:
    return PreparationFailure(
        status=SearchStatus.NOT_FOUND,
        query_source=QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL,
        detected_candle_count=detected_candle_count,
        window_size=window_size,
        warnings=tuple(warnings),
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
    missing_tail_intervals = ceil(end_gap / duration) if end_gap > timedelta(0) else 0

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
    offsets = ()
    db_length = actual_count
    if any(b.open_time - a.open_time != duration for a, b in pairwise(candles)):
        elapsed = [c.open_time - first_open for c in candles]
        if any(delta % duration for delta in elapsed) or any(
            b <= a for a, b in pairwise(elapsed)
        ):
            return DbCoverage(
                usable=False,
                warning=_warning(
                    WarningCode.DB_OHLCV_PARTIAL_COVERAGE,
                    "db_ohlcv timestamps are not on a strictly increasing interval grid",
                ),
            )
        db_length = elapsed[-1] // duration + 1
        offsets = tuple(delta // duration for delta in elapsed) + tuple(
            range(db_length, db_length + missing_tail_intervals)
        )
    warning = None
    if missing_tail_intervals:
        warning = _warning(
            WarningCode.DB_OHLCV_RECENT_LAG,
            "db_ohlcv coverage is sufficient but tail data is missing: "
            f"end_gap={end_gap}",
        )
    return DbCoverage(
        usable=True,
        detected_candle_count=db_length + missing_tail_intervals,
        interval_offsets=offsets,
        missing_tail_intervals=missing_tail_intervals,
        warning=warning,
    )


def _warning(code: WarningCode, message: str | None = None) -> WarningMessage:
    return WarningMessage(code=code, message=message)
