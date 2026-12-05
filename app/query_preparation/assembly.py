from dataclasses import replace
from statistics import fmean

from app.candle_features.encoding import (
    build_candle_window_feature,
    build_feature_point_window_feature,
    candle_feature_points,
    choose_window_size,
    resample_series,
)
from app.candle_features.models import SUPPORTED_WINDOW_SIZES, CandleFeaturePoint
from app.contracts.search import WarningMessage
from app.core.monitoring import observed_stage
from app.query_preparation.models import (
    PreparationFailure,
    PreparedQuery,
    ResolvedQuerySource,
)
from app.query_preparation.projection import (
    project_db_input_pattern,
    project_feature_input_pattern,
    project_hybrid_input_pattern,
)
from app.shared.enums import QuerySourceType, SearchStatus, WarningCode


class QueryFeatureAssembler:
    """Build the search feature and frontend projection for a resolved source."""

    @observed_stage("feature_assembly")
    def assemble(
        self,
        source: ResolvedQuerySource,
    ) -> PreparedQuery | PreparationFailure:
        if source.source == QuerySourceType.DB_OHLCV:
            window_size = choose_window_size(len(source.candles))
        elif source.source == QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL:
            window_size = choose_window_size(source.detected_candle_count)
        else:
            window_size = len(source.image_points)

        if window_size not in SUPPORTED_WINDOW_SIZES:
            return PreparationFailure(
                status=SearchStatus.INVALID_REQUEST,
                query_source=source.source,
                detected_candle_count=source.detected_candle_count,
                window_size=window_size,
                warnings=(
                    _warning(
                        WarningCode.INVALID_SEARCH_OPTION,
                        f"unsupported window_size: {window_size}",
                    ),
                ),
            )

        if source.source == QuerySourceType.DB_OHLCV:
            feature = build_candle_window_feature(
                source.candles,
                window_size=window_size,
            )
            extraction_confidence = 1.0
        elif source.source == QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL:
            combined_points = _hybrid_feature_points(source)
            feature = build_feature_point_window_feature(
                combined_points,
                window_size=window_size,
            )
            extraction_confidence = _hybrid_extraction_confidence(source)
        else:
            feature = build_feature_point_window_feature(
                source.image_points,
                window_size=window_size,
                native_close_levels=source.native_close_levels,
            )
            if source.image_price_channels:
                feature = replace(
                    feature,
                    image_price_channels=source.image_price_channels,
                    image_price_mask=source.image_price_mask,
                )
            extraction_confidence = round(source.image_quality_score, 6)

        warnings = list(source.warnings)
        if source.source == QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL:
            warnings.append(
                _warning(
                    WarningCode.IMAGE_TAIL_PATCHED,
                    (
                        f"patched {source.missing_tail_intervals} recent "
                        "missing intervals from image-extracted candle structure"
                    ),
                )
            )
        return PreparedQuery(
            candles=source.candles,
            feature=feature,
            display_price_levels=_display_price_levels(source, feature.vector),
            detected_candle_count=source.detected_candle_count,
            extraction_confidence=extraction_confidence,
            source=source.source,
            warnings=warnings,
        )


def _hybrid_feature_points(
    source: ResolvedQuerySource,
) -> list[CandleFeaturePoint]:
    db_points = candle_feature_points(source.candles)
    image_tail_points = _aligned_image_tail_points(
        db_points=db_points,
        image_points=source.image_points,
        missing_tail_intervals=source.missing_tail_intervals,
    )
    return [*db_points, *image_tail_points]


def _aligned_image_tail_points(
    *,
    db_points: list[CandleFeaturePoint],
    image_points: list[CandleFeaturePoint],
    missing_tail_intervals: int,
) -> list[CandleFeaturePoint]:
    total = len(db_points) + missing_tail_intervals
    if total > max(SUPPORTED_WINDOW_SIZES) and len(image_points) == max(
        SUPPORTED_WINDOW_SIZES
    ):
        # The extractor caps its sample grid. Match its time axis to native candles before splicing.
        fields = (
            "price_level",
            "signed_body_ratio",
            "upper_wick_ratio",
            "lower_wick_ratio",
        )
        channels = {
            field: resample_series([getattr(p, field) for p in image_points], total)
            for field in fields
        }
        image_points = [
            CandleFeaturePoint(
                **{field: values[i] for field, values in channels.items()},
                volume_ratio=image_points[
                    round(i * (len(image_points) - 1) / (total - 1))
                ].volume_ratio,
            )
            for i in range(total)
        ]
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
    if tail_start == len(db_points) and tail_start >= 3:
        # Estimate the pixel-to-log-price slope using only candles observed by both sources.
        image_overlap = [point.price_level for point in image_points[:tail_start]]
        db_overlap = [point.price_level for point in db_points]
        image_mean, db_mean = fmean(image_overlap), fmean(db_overlap)
        image_var = sum((v - image_mean) ** 2 for v in image_overlap)
        db_var = sum((v - db_mean) ** 2 for v in db_overlap)
        covariance = sum(
            (a - image_mean) * (b - db_mean)
            for a, b in zip(image_overlap, db_overlap, strict=True)
        )
        if covariance > 0 and covariance**2 >= 0.8 * image_var * db_var: price_scale = covariance/image_var  # fmt: skip # noqa: E701
    db_join_price = db_points[-1].price_level

    return [
        CandleFeaturePoint(
            price_level=(
                db_join_price
                + (point.price_level - image_bridge.price_level) * price_scale
            ),
            signed_body_ratio=point.signed_body_ratio,
            upper_wick_ratio=point.upper_wick_ratio,
            lower_wick_ratio=point.lower_wick_ratio,
            volume_ratio=point.volume_ratio,
        )
        for point in image_tail
    ]


def _hybrid_extraction_confidence(source: ResolvedQuerySource) -> float:
    db_candle_count = len(source.candles)
    total_count = db_candle_count + source.missing_tail_intervals
    if total_count <= 0:
        return 0.0
    bounded_quality = min(1.0, max(0.0, source.image_quality_score))
    weighted_confidence = (
        db_candle_count + (source.missing_tail_intervals * bounded_quality)
    ) / total_count
    return round(weighted_confidence, 6)


def _display_price_levels(
    source: ResolvedQuerySource,
    feature_vector: tuple[float, ...],
) -> list[float]:
    window_size = len(feature_vector) // 4
    if source.source == QuerySourceType.DB_OHLCV:
        return project_db_input_pattern(source.candles, window_size)
    if source.source == QuerySourceType.DB_OHLCV_WITH_IMAGE_TAIL:
        return project_hybrid_input_pattern(
            candles=source.candles,
            feature_vector=feature_vector,
            detected_candle_count=source.detected_candle_count,
        )
    return project_feature_input_pattern(
        feature_vector, image_points=source.image_points
    )


def _warning(code: WarningCode, message: str | None = None) -> WarningMessage:
    return WarningMessage(code=code, message=message)
