from dataclasses import dataclass

from app.chart_interpretation.image.candle_masks import (
    ColorMaskSelection,
    clean_candle_component_mask,
    combine_masks,
    detect_candle_color_masks,
    remove_horizontal_overlay_lines,
)
from app.chart_interpretation.image.chart_region import (
    ChartRegionDetection,
    detect_chart_region,
)

_INDICATOR_BAND_HEIGHT_RATIO = 0.07
_MIN_CANDLE_MASK_DENSITY_RATIO = 0.0005


@dataclass(frozen=True)
class ColorCandleDetection:
    crop_height: int
    crop_width: int
    crop_x_start: int
    color_selection: ColorMaskSelection
    color_masks: list
    candle_mask: object
    region_detection: ChartRegionDetection


def prepare_color_candle_detection(
    cv2,
    np,
    image,
    target_window_size: int,
    *,
    trim_indicator_band: bool,
    region_detection: ChartRegionDetection | None = None,
) -> ColorCandleDetection | None:
    region_detection = region_detection or detect_chart_region(
        cv2,
        np,
        image,
        target_window_size,
    )
    y_start, y_end, x_start, x_end = region_detection.region.as_tuple()
    if y_end <= y_start or x_end <= x_start:
        return None

    crop = image[y_start:y_end, x_start:x_end]
    crop_height, crop_width = crop.shape[:2]
    if crop_width <= 0 or crop_height <= 0:
        return None

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    color_selection = detect_candle_color_masks(cv2, np, hsv, target_window_size)
    color_masks = [mask.copy() for mask in color_selection.masks]
    if trim_indicator_band:
        indicator_band_height = int(crop_height * _INDICATOR_BAND_HEIGHT_RATIO)
        if indicator_band_height > 0:
            for mask in color_masks:
                mask[:indicator_band_height, :] = 0

    color_masks = [
        clean_candle_component_mask(
            cv2,
            np,
            remove_horizontal_overlay_lines(cv2, np, mask),
            target_window_size,
        )
        for mask in color_masks
    ]
    candle_mask = combine_masks(cv2, np, color_masks, crop_height, crop_width)
    return ColorCandleDetection(
        crop_height=crop_height,
        crop_width=crop_width,
        crop_x_start=x_start,
        color_selection=color_selection,
        color_masks=color_masks,
        candle_mask=candle_mask,
        region_detection=region_detection,
    )


def has_sufficient_candle_mask(cv2, detection: ColorCandleDetection) -> bool:
    minimum_pixels = max(
        16,
        detection.crop_width * detection.crop_height * _MIN_CANDLE_MASK_DENSITY_RATIO,
    )
    return cv2.countNonZero(detection.candle_mask) >= minimum_pixels


def sparse_monochrome_foreground(cv2, dark_mask, light_mask):
    total_pixels = dark_mask.shape[0] * dark_mask.shape[1]
    dark_count = cv2.countNonZero(dark_mask)
    light_count = cv2.countNonZero(light_mask)
    candidates = []
    for mask, count in ((dark_mask, dark_count), (light_mask, light_count)):
        density = count / max(1, total_pixels)
        if 0.001 <= density <= 0.25:
            candidates.append((density, mask))
    if candidates:
        return min(candidates, key=lambda item: item[0])[1]
    if dark_count and dark_count <= light_count:
        return dark_mask
    if light_count and light_count < total_pixels * 0.5:
        return light_mask
    return dark_mask


__all__ = [
    "ColorCandleDetection",
    "has_sufficient_candle_mask",
    "prepare_color_candle_detection",
    "sparse_monochrome_foreground",
]
