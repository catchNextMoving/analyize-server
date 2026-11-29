import logging
from collections.abc import Callable
from time import perf_counter

from app.candle_features.encoding import choose_window_size
from app.chart_interpretation.image.image_candle_count import estimate_candle_count
from app.chart_interpretation.image.periodic_candle_count import (
    estimate_periodic_candle_count,
)
from app.chart_interpretation.image.preprocessing import (
    ImageCandlePreprocessing,
    estimate_visible_candle_x_range,
)
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.chart_interpretation.shape.candle_count import (
    resolve_candle_count_estimate,
    temporal_candle_count_estimate_from_metadata,
)
from app.chart_interpretation.shape.shape_fallbacks import (
    extract_colored_candle_points,
    extract_monochrome_candle_points,
)
from app.chart_interpretation.shape.shape_models import ShapePointExtraction
from app.chart_interpretation.shape.shape_postprocessing import (
    with_normalized_feature_points,
)
from app.chart_interpretation.shape.shape_quality import (
    IMAGE_FEATURE_EXTRACTION_FAILED_MESSAGE,
    LOW_IMAGE_QUALITY_MESSAGE,
    ImageExtractionQuality,
    ImageShapeExtractionResult,
)
from app.chart_interpretation.shape.shape_sampling import (
    extract_binned_candle_points,
    extract_sequence_points,
)
from app.contracts.search import WarningMessage
from app.core.deadline import current_request_id
from app.core.monitoring import observed_stage
from app.shared.enums import WarningCode
from app.shared.numeric import clamp

logger = logging.getLogger(__name__)


class ImageShapeExtractor:
    """Orchestrate normalized candle-shape extraction from chart pixels."""

    def __init__(
        self,
        extraction_function: Callable[..., ImageShapeExtractionResult] | None = None,
    ) -> None:
        self.extraction_function = extraction_function or self._extract_shape_points

    @observed_stage("image_shape")
    def extract_shape_points(
        self,
        metadata: ExtractedChartMetadata,
        image_bytes: bytes | None,
        target_window_size: int | None,
    ) -> ImageShapeExtractionResult:
        started_at = perf_counter()
        try:
            return self.extraction_function(
                metadata=metadata,
                image_bytes=image_bytes,
                target_window_size=target_window_size,
            )
        except Exception as exc:
            logger.warning(
                "Image shape extraction failed",
                extra={
                    "request_id": current_request_id(),
                    "failure_stage": "image_shape_extraction",
                    "error_type": type(exc).__name__,
                    "elapsed_ms": round((perf_counter() - started_at) * 1000),
                },
            )
            return _failed_shape_extraction("image candle structure extraction failed")

    def _extract_shape_points(
        self,
        metadata: ExtractedChartMetadata,
        image_bytes: bytes | None,
        target_window_size: int | None,
    ) -> ImageShapeExtractionResult:
        if not image_bytes:
            return _failed_shape_extraction("image bytes are missing")
        try:
            import cv2
            import numpy as np
        except ImportError:
            return _failed_shape_extraction("OpenCV is not installed")

        image_array = np.frombuffer(image_bytes, dtype=np.uint8)
        image = cv2.imdecode(image_array, cv2.IMREAD_COLOR)
        if image is None:
            return _failed_shape_extraction("OpenCV could not decode image")

        preprocessing = ImageCandlePreprocessing(cv2, np, image)
        temporal_count = temporal_candle_count_estimate_from_metadata(metadata)
        pixel_count = estimate_candle_count(
            cv2,
            np,
            image,
            preprocessing=preprocessing,
        )
        periodic_pixel_lower_bound = (
            pixel_count
            if preprocessing.region_detection().method == "price_volume_split"
            else None
        )
        periodic_count = estimate_periodic_candle_count(
            cv2,
            np,
            image,
            expected_count=temporal_count,
            pixel_count_estimate=periodic_pixel_lower_bound,
            preprocessing=preprocessing,
        )
        candle_count = resolve_candle_count_estimate(
            metadata,
            pixel_count,
            periodic_count,
            temporal_count,
        )
        selected_window_size = _target_window_size(
            target_window_size,
            candle_count,
        )
        if selected_window_size is None:
            return _failed_shape_extraction(IMAGE_FEATURE_EXTRACTION_FAILED_MESSAGE)
        extraction = _extract_with_fallbacks(
            cv2,
            np,
            image,
            selected_window_size,
            preprocessing=preprocessing,
        )
        quality = _extraction_quality(
            extraction,
            selected_window_size,
            candle_count,
        )
        warnings = (
            []
            if quality.is_usable
            else [
                WarningMessage(
                    code=WarningCode.LOW_IMAGE_QUALITY,
                    message=LOW_IMAGE_QUALITY_MESSAGE,
                )
            ]
        )
        return ImageShapeExtractionResult(
            points=extraction.points,
            quality=quality,
            warnings=warnings,
        )


def _target_window_size(
    requested_window_size: int | None,
    candle_count: int | None,
) -> int | None:
    if requested_window_size is not None:
        return requested_window_size
    if candle_count is not None:
        return choose_window_size(candle_count)
    return None


def _extract_with_fallbacks(
    cv2,
    np,
    image,
    target_window_size: int,
    *,
    preprocessing: ImageCandlePreprocessing | None = None,
) -> ShapePointExtraction:
    if (
        preprocessing is not None
        and (sequence := preprocessing.candle_sequence()) is not None
    ):
        return extract_sequence_points(
            sequence, preprocessing.region_detection(), target_window_size
        )
    extraction = extract_binned_candle_points(
        cv2,
        np,
        image,
        target_window_size,
    )
    if extraction.points:
        return extraction

    extraction = extract_colored_candle_points(
        cv2,
        np,
        image,
        target_window_size,
    )
    if extraction.points:
        return with_normalized_feature_points(extraction)

    extraction = extract_monochrome_candle_points(
        cv2,
        np,
        image,
        target_window_size,
    )
    return with_normalized_feature_points(extraction)


def _extraction_quality(
    extraction: ShapePointExtraction,
    target_window_size: int,
    candle_count: int | None,
) -> ImageExtractionQuality:
    body_detection_ratio = min(
        1.0,
        extraction.direct_detection_count / max(1, target_window_size),
    )
    wick_detection_ratio = min(
        1.0,
        extraction.wick_detection_count / max(1, extraction.evidence_count),
    )
    output_coverage_ratio = min(
        1.0,
        len(extraction.points) / max(1, target_window_size),
    )
    quality_score = clamp(
        (body_detection_ratio * 0.65)
        + (wick_detection_ratio * 0.15)
        + (extraction.region_confidence * 0.10)
        + (output_coverage_ratio * 0.10),
        0.0,
        1.0,
    )
    return ImageExtractionQuality(
        chart_region_detected=(
            extraction.region_method is not None and not extraction.region_fallback_used
        ),
        chart_region_method=extraction.region_method,
        chart_region_confidence=extraction.region_confidence,
        chart_region_fallback_used=extraction.region_fallback_used,
        candle_count_estimate=candle_count or len(extraction.points) or None,
        body_detection_ratio=body_detection_ratio,
        wick_detection_ratio=wick_detection_ratio,
        quality_score=quality_score,
    )


def _failed_shape_extraction(message: str) -> ImageShapeExtractionResult:
    return ImageShapeExtractionResult(
        points=[],
        quality=ImageExtractionQuality(),
        warnings=[
            WarningMessage(
                code=WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED,
                message=message,
            )
        ],
    )


__all__ = [
    "ImageShapeExtractor",
    "estimate_candle_count",
    "estimate_visible_candle_x_range",
]
