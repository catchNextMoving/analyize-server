from dataclasses import dataclass

from app.candle_features.models import CandleFeaturePoint


@dataclass(frozen=True)
class ImageShapePoint:
    price_level: float
    signed_body_ratio: float
    upper_wick_ratio: float
    lower_wick_ratio: float
    vertical_span: float = 0.0

    def to_feature_point(self) -> CandleFeaturePoint:
        return CandleFeaturePoint(
            price_level=self.price_level,
            signed_body_ratio=self.signed_body_ratio,
            upper_wick_ratio=self.upper_wick_ratio,
            lower_wick_ratio=self.lower_wick_ratio,
            volume_ratio=None,
        )


@dataclass(frozen=True)
class DetectedCandlePoint:
    x_position: float
    point: ImageShapePoint


@dataclass(frozen=True)
class ShapePointExtraction:
    points: list[CandleFeaturePoint]
    direct_detection_count: int = 0
    evidence_count: int = 0
    wick_detection_count: int = 0
    region_confidence: float = 0.0
    region_method: str | None = None
    region_fallback_used: bool = False
