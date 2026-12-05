from dataclasses import dataclass

from app.shared.validation import require_finite

SUPPORTED_WINDOW_SIZES = (12, 24, 48, 72, 96, 120, 144)


WINDOW_STRIDES = {
    12: 4,
    24: 8,
    48: 12,
    72: 12,
    96: 12,
    120: 12,
    144: 12,
}


PER_CANDLE_FEATURE_COUNT = 4


FEATURE_VERSION = "chart-window-v1"


@dataclass(frozen=True)
class CandleFeaturePoint:
    price_level: float
    signed_body_ratio: float
    upper_wick_ratio: float
    lower_wick_ratio: float
    volume_ratio: float | None = None
    # Optional image-space display geometry; never part of the search vector.
    display_price_level: float | None = None

    def __post_init__(self) -> None:
        for field_name in (
            "price_level",
            "signed_body_ratio",
            "upper_wick_ratio",
            "lower_wick_ratio",
        ):
            require_finite(getattr(self, field_name), field_name)
        if self.volume_ratio is not None:
            require_finite(self.volume_ratio, "volume_ratio")
        if self.display_price_level is not None:
            require_finite(self.display_price_level, "display_price_level")


@dataclass(frozen=True)
class WindowFeature:
    window_size: int
    dimension: int
    feature_version: str
    vector: tuple[float, ...]
    image_price_channels: tuple[tuple[float, ...], ...] = ()
    image_price_mask: tuple[bool, ...] = ()

    def __post_init__(self) -> None:
        if self.window_size not in SUPPORTED_WINDOW_SIZES:
            raise ValueError(f"unsupported window_size: {self.window_size}")
        expected_dimension = self.window_size * PER_CANDLE_FEATURE_COUNT
        if self.dimension != expected_dimension:
            raise ValueError(
                f"dimension must be {expected_dimension} for window_size={self.window_size}"
            )
        vector = tuple(self.vector)
        if len(vector) != self.dimension:
            raise ValueError(f"vector length must match dimension={self.dimension}")
        for value in vector:
            require_finite(value, "vector value")
        object.__setattr__(self, "vector", vector)
