from dataclasses import dataclass

from app.candle_features.models import CandleFeaturePoint
from app.contracts.search import WarningMessage

MIN_SHAPE_EXTRACTION_QUALITY = 0.35
IMAGE_FEATURE_EXTRACTION_FAILED_MESSAGE = (
    "이미지로부터 차트 특징을 추출하지 못했습니다. 이미지를 다시 첨부해 주세요."
)
LOW_IMAGE_QUALITY_MESSAGE = "이미지 품질이 저조합니다. 다른 이미지를 선택해 주세요."


@dataclass(frozen=True)
class ImageExtractionQuality:
    chart_region_detected: bool = False
    chart_region_method: str | None = None
    chart_region_confidence: float = 0.0
    chart_region_fallback_used: bool = False
    candle_count_estimate: int | None = None
    body_detection_ratio: float = 0.0
    wick_detection_ratio: float = 0.0
    quality_score: float = 0.0

    @property
    def is_usable(self) -> bool:
        region_available = self.chart_region_detected or self.chart_region_fallback_used
        return region_available and self.quality_score >= MIN_SHAPE_EXTRACTION_QUALITY


@dataclass(frozen=True)
class ImageShapeExtractionResult:
    points: list[CandleFeaturePoint]
    quality: ImageExtractionQuality
    warnings: list[WarningMessage]
    native_close_levels: tuple[float, ...] = ()
    image_price_channels: tuple[tuple[float, ...], ...] = ()
    image_price_mask: tuple[bool, ...] = ()

    @property
    def is_usable(self) -> bool:
        return bool(self.points) and self.quality.is_usable
