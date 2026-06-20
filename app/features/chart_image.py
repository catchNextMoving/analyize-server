import re
from dataclasses import dataclass
from datetime import datetime, timezone

from app.domain.enums import CandleInterval, WarningCode
from app.domain.models import Candle, CandleFeaturePoint
from app.schemas.analysis import AnalysisSearchRequest, DateRange, WarningMessage


@dataclass(frozen=True)
class ExtractedChartMetadata:
    symbol: str | None
    interval: CandleInterval | None
    date_range: DateRange | None
    warnings: list[WarningMessage]
    exchange: str | None = None
    chart_type: str | None = None
    confidence: float | None = None
    uncertain_fields: tuple[str, ...] = ()
    visible_time_ticks: tuple[str, ...] = ()
    date_range_is_inferred: bool = False
    date_range_inference_reason: str | None = None

    @property
    def missing_fields(self) -> list[str]:
        missing: list[str] = []
        if not self.symbol:
            missing.append("symbol")
        if self.interval is None:
            missing.append("interval")
        if self.date_range is None:
            missing.append("date_range")
        return missing


class ChartMetadataExtractor:
    """Extracts chart-identifying metadata before DB lookup.

    The baseline implementation trusts structured fields from Spring first and
    only uses lightweight text hints from prompt/filename as a fallback. Pixel
    OCR can replace this class without changing the search pipeline.
    """

    def extract(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> ExtractedChartMetadata:
        text_context = " ".join(
            value
            for value in (request.prompt_text, request.image_ref, image_filename)
            if value
        )
        warnings = _image_quality_warnings(image_bytes)
        return ExtractedChartMetadata(
            symbol=request.symbol or _extract_symbol(text_context),
            interval=request.interval or _extract_interval(text_context),
            date_range=request.date_range or _extract_date_range(text_context),
            warnings=warnings,
        )


class ImageCandleExtractor:
    """Fallback extractor used only when DB OHLCV lookup misses.

    A production implementation should detect candle bodies/wicks from pixels.
    The base implementation intentionally returns no candles instead of
    fabricating price data.
    """

    def extract_candles(
        self,
        metadata: ExtractedChartMetadata,
        image_bytes: bytes | None,
        target_window_size: int,
    ) -> list[Candle]:
        del metadata, image_bytes, target_window_size
        return []


@dataclass(frozen=True)
class ImageExtractionQuality:
    chart_region_detected: bool = False
    candle_count_estimate: int | None = None
    body_detection_ratio: float = 0.0
    wick_detection_ratio: float = 0.0
    quality_score: float = 0.0


@dataclass(frozen=True)
class ImageShapeExtractionResult:
    points: list[CandleFeaturePoint]
    quality: ImageExtractionQuality
    warnings: list[WarningMessage]


class ImageShapeExtractor:
    """Extracts normalized candle-shape points from pixels.

    The production OpenCV implementation should output normalized structural
    points, not fabricated absolute OHLCV prices. Those points can feed the
    same fixed-window embedding builder used by DB candles.
    """

    def extract_shape_points(
        self,
        metadata: ExtractedChartMetadata,
        image_bytes: bytes | None,
        target_window_size: int,
    ) -> ImageShapeExtractionResult:
        del metadata
        if not image_bytes:
            return _failed_shape_extraction("image bytes are missing")
        try:
            import cv2
            import numpy as np
        except Exception:
            return _failed_shape_extraction("OpenCV is not installed")

        image_array = np.frombuffer(image_bytes, dtype=np.uint8)
        image = cv2.imdecode(image_array, cv2.IMREAD_COLOR)
        if image is None:
            return _failed_shape_extraction("OpenCV could not decode image")

        points = _extract_binned_candle_points(cv2, np, image, target_window_size)
        if not points:
            points = _extract_colored_candle_points(cv2, np, image, target_window_size)
        if not points:
            points = _extract_monochrome_candle_points(cv2, np, image, target_window_size)
        quality = ImageExtractionQuality(
            chart_region_detected=bool(points),
            candle_count_estimate=len(points) or None,
            body_detection_ratio=min(1.0, len(points) / max(1, target_window_size)),
            wick_detection_ratio=1.0 if points else 0.0,
            quality_score=min(1.0, len(points) / max(1, target_window_size)),
        )
        if quality.quality_score < 0.35:
            return ImageShapeExtractionResult(
                points=points,
                quality=quality,
                warnings=[
                    WarningMessage(
                        code=WarningCode.IMAGE_CANDLE_EXTRACTION_FAILED,
                        message=f"image shape extraction quality is low: {quality.quality_score:.2f}",
                    )
                ],
            )
        return ImageShapeExtractionResult(
            points=points,
            quality=quality,
            warnings=[],
        )


def _extract_binned_candle_points(cv2, np, image, target_window_size: int) -> list[CandleFeaturePoint]:
    y_start, y_end, x_start, x_end = _detect_chart_region(cv2, np, image, target_window_size)
    if y_end <= y_start or x_end <= x_start:
        return []

    crop = image[y_start:y_end, x_start:x_end]
    crop_height, crop_width = crop.shape[:2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    green_mask = cv2.inRange(hsv, np.array([35, 25, 25]), np.array([95, 255, 255]))
    red_mask_low = cv2.inRange(hsv, np.array([0, 25, 25]), np.array([15, 255, 255]))
    red_mask_high = cv2.inRange(hsv, np.array([155, 25, 25]), np.array([179, 255, 255]))
    red_mask = cv2.bitwise_or(red_mask_low, red_mask_high)
    candle_mask = cv2.bitwise_or(green_mask, red_mask)

    candle_mask = _remove_large_overlay_components(cv2, np, candle_mask, target_window_size)
    bin_width = max(1, crop_width / target_window_size)
    raw_points: list[CandleFeaturePoint | None] = []
    valid_count = 0
    for index in range(target_window_size):
        left = int(round(index * bin_width))
        right = int(round((index + 1) * bin_width))
        if right <= left:
            right = left + 1
        right = min(crop_width, right)
        mask_slice = candle_mask[:, left:right]
        ys, xs = np.where(mask_slice > 0)
        if len(ys) < 3:
            raw_points.append(None)
            continue
        green_count = int(cv2.countNonZero(green_mask[:, left:right]))
        red_count = int(cv2.countNonZero(red_mask[:, left:right]))
        is_bullish = green_count >= red_count
        dominant_mask = green_mask[:, left:right] if is_bullish else red_mask[:, left:right]
        body_ys, _ = np.where(dominant_mask > 0)
        if len(body_ys) < 2:
            body_ys = ys

        wick_top = int(np.min(ys))
        wick_bottom = int(np.max(ys))
        body_top = int(np.percentile(body_ys, 10))
        body_bottom = int(np.percentile(body_ys, 90))
        total_range = max(1, wick_bottom - wick_top)
        close_y = body_top if is_bullish else body_bottom
        price_level = 1.0 - (close_y / max(1, crop_height - 1))
        signed_body_ratio = (body_bottom - body_top) / total_range
        if not is_bullish:
            signed_body_ratio *= -1

        raw_points.append(
            CandleFeaturePoint(
                price_level=float(price_level),
                signed_body_ratio=_clamp(float(signed_body_ratio), -1.0, 1.0),
                upper_wick_ratio=_clamp((body_top - wick_top) / total_range, 0.0, 1.0),
                lower_wick_ratio=_clamp((wick_bottom - body_bottom) / total_range, 0.0, 1.0),
            )
        )
        valid_count += 1

    if valid_count < max(3, target_window_size // 8):
        return []
    return _fill_missing_feature_points(raw_points)


def _detect_chart_region(cv2, np, image, target_window_size: int) -> tuple[int, int, int, int]:
    height, width = image.shape[:2]
    fallback = (
        int(height * 0.34),
        int(height * 0.69),
        int(width * 0.02),
        int(width * 0.86),
    )
    green_mask, red_mask = _colored_candle_masks(cv2, np, image, saturation_floor=20, value_floor=20)
    candle_mask = cv2.bitwise_or(green_mask, red_mask)
    candle_mask[: int(height * 0.05), :] = 0
    candle_mask[int(height * 0.90) :, :] = 0
    candle_mask[:, int(width * 0.94) :] = 0
    candle_mask = _remove_large_overlay_components(cv2, np, candle_mask, target_window_size)
    ys, xs = np.where(candle_mask > 0)
    if len(xs) < max(20, target_window_size // 2):
        return fallback

    x_min = int(np.percentile(xs, 1))
    x_max = int(np.percentile(xs, 99))
    y_min = int(np.percentile(ys, 1))
    y_max = int(np.percentile(ys, 99))
    if x_max - x_min < width * 0.20 or y_max - y_min < height * 0.10:
        return fallback

    x_margin = max(4, int((x_max - x_min) * 0.04))
    y_margin = max(4, int((y_max - y_min) * 0.10))
    return (
        max(0, y_min - y_margin),
        min(height, y_max + y_margin + 1),
        max(0, x_min - x_margin),
        min(width, x_max + x_margin + 1),
    )


def _colored_candle_masks(cv2, np, image, saturation_floor: int = 25, value_floor: int = 25):
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    green_mask = cv2.inRange(hsv, np.array([35, saturation_floor, value_floor]), np.array([95, 255, 255]))
    red_mask_low = cv2.inRange(hsv, np.array([0, saturation_floor, value_floor]), np.array([15, 255, 255]))
    red_mask_high = cv2.inRange(hsv, np.array([155, saturation_floor, value_floor]), np.array([179, 255, 255]))
    red_mask = cv2.bitwise_or(red_mask_low, red_mask_high)
    return green_mask, red_mask


def _remove_large_overlay_components(cv2, np, mask, target_window_size: int):
    component_count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    cleaned = np.zeros_like(mask)
    max_component_width = max(8, mask.shape[1] // max(8, target_window_size // 2))
    for label in range(1, component_count):
        x, _y, width, height, area = stats[label]
        if area < 2:
            continue
        if width > max_component_width and width > height * 2:
            continue
        if x == 0 and width > max_component_width:
            continue
        cleaned[labels == label] = 255
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 2))
    return cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, kernel)


def _fill_missing_feature_points(points: list[CandleFeaturePoint | None]) -> list[CandleFeaturePoint]:
    valid_indices = [index for index, point in enumerate(points) if point is not None]
    if not valid_indices:
        return []
    filled: list[CandleFeaturePoint] = []
    for index, point in enumerate(points):
        if point is not None:
            filled.append(point)
            continue
        previous_indices = [valid_index for valid_index in valid_indices if valid_index < index]
        next_indices = [valid_index for valid_index in valid_indices if valid_index > index]
        if not previous_indices:
            filled.append(points[next_indices[0]])  # type: ignore[arg-type]
            continue
        if not next_indices:
            filled.append(points[previous_indices[-1]])  # type: ignore[arg-type]
            continue
        previous_index = previous_indices[-1]
        next_index = next_indices[0]
        previous_point = points[previous_index]
        next_point = points[next_index]
        assert previous_point is not None
        assert next_point is not None
        ratio = (index - previous_index) / (next_index - previous_index)
        filled.append(_interpolate_feature_point(previous_point, next_point, ratio))
    return filled


def _interpolate_feature_point(
    left: CandleFeaturePoint,
    right: CandleFeaturePoint,
    ratio: float,
) -> CandleFeaturePoint:
    return CandleFeaturePoint(
        price_level=_lerp(left.price_level, right.price_level, ratio),
        signed_body_ratio=_lerp(left.signed_body_ratio, right.signed_body_ratio, ratio),
        upper_wick_ratio=_lerp(left.upper_wick_ratio, right.upper_wick_ratio, ratio),
        lower_wick_ratio=_lerp(left.lower_wick_ratio, right.lower_wick_ratio, ratio),
    )


def _lerp(left: float, right: float, ratio: float) -> float:
    return left + (right - left) * ratio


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


def _extract_colored_candle_points(cv2, np, image, target_window_size: int) -> list[CandleFeaturePoint]:
    height, width = image.shape[:2]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)

    green_mask = cv2.inRange(hsv, np.array([35, 35, 35]), np.array([95, 255, 255]))
    red_mask_low = cv2.inRange(hsv, np.array([0, 35, 35]), np.array([12, 255, 255]))
    red_mask_high = cv2.inRange(hsv, np.array([160, 35, 35]), np.array([179, 255, 255]))
    red_mask = cv2.bitwise_or(red_mask_low, red_mask_high)
    candle_mask = cv2.bitwise_or(green_mask, red_mask)

    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2))
    candle_mask = cv2.morphologyEx(candle_mask, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(candle_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    body_candidates: list[tuple[int, int, int, int, bool]] = []
    min_body_width = max(2, width // 500)
    min_body_height = max(3, height // 150)
    max_body_width = max(6, width // max(8, target_window_size // 2))

    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if w < min_body_width or h < min_body_height or w > max_body_width:
            continue
        if y < height * 0.03 or y + h > height * 0.97:
            continue
        green_area = int(cv2.countNonZero(green_mask[y:y + h, x:x + w]))
        red_area = int(cv2.countNonZero(red_mask[y:y + h, x:x + w]))
        if green_area + red_area < max(3, w * h * 0.2):
            continue
        body_candidates.append((x, y, w, h, green_area >= red_area))

    if not body_candidates:
        return []

    merged_bodies = _merge_nearby_bodies(body_candidates)
    points: list[CandleFeaturePoint] = []
    for x, y, w, h, is_bullish in merged_bodies:
        x_start = max(0, x - max(1, w // 2))
        x_end = min(width, x + w + max(1, w // 2))
        column_mask = candle_mask[:, x_start:x_end]
        ys = np.where(column_mask > 0)[0]
        if len(ys) == 0:
            wick_top = y
            wick_bottom = y + h
        else:
            wick_top = int(max(0, ys.min()))
            wick_bottom = int(min(height - 1, ys.max()))

        body_top = y
        body_bottom = y + h
        total_range = max(1, wick_bottom - wick_top)
        close_y = body_top if is_bullish else body_bottom
        price_level = 1.0 - (close_y / max(1, height - 1))
        signed_body_ratio = h / total_range
        if not is_bullish:
            signed_body_ratio *= -1

        points.append(
            CandleFeaturePoint(
                price_level=float(price_level),
                signed_body_ratio=_clamp(signed_body_ratio, -1.0, 1.0),
                upper_wick_ratio=_clamp((body_top - wick_top) / total_range, 0.0, 1.0),
                lower_wick_ratio=_clamp((wick_bottom - body_bottom) / total_range, 0.0, 1.0),
            )
        )

    return points


def _extract_monochrome_candle_points(cv2, np, image, target_window_size: int) -> list[CandleFeaturePoint]:
    y_start, y_end, x_start, x_end = _detect_monochrome_chart_region(image)
    crop = image[y_start:y_end, x_start:x_end]
    if crop.size == 0:
        return []

    crop_height, crop_width = crop.shape[:2]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    blurred = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(blurred, 40, 120)
    dark_mask = cv2.inRange(gray, 0, 90)
    light_mask = cv2.inRange(gray, 165, 255)
    foreground_mask = _sparse_monochrome_foreground(cv2, dark_mask, light_mask)
    candle_mask = cv2.bitwise_or(edges, foreground_mask)
    candle_mask = _remove_large_overlay_components(cv2, np, candle_mask, target_window_size)

    bin_width = max(1, crop_width / target_window_size)
    raw_points: list[CandleFeaturePoint | None] = []
    valid_count = 0
    previous_price_level: float | None = None
    for index in range(target_window_size):
        left = int(round(index * bin_width))
        right = min(crop_width, int(round((index + 1) * bin_width)))
        if right <= left:
            right = min(crop_width, left + 1)
        mask_slice = candle_mask[:, left:right]
        ys, xs = np.where(mask_slice > 0)
        if len(ys) < 3:
            raw_points.append(None)
            continue

        wick_top = int(np.min(ys))
        wick_bottom = int(np.max(ys))
        column_density = np.sum(mask_slice > 0, axis=1)
        dense_threshold = max(1, int(np.percentile(column_density[column_density > 0], 65)))
        body_rows = np.where(column_density >= dense_threshold)[0]
        if len(body_rows) < 2:
            body_top = int(np.percentile(ys, 25))
            body_bottom = int(np.percentile(ys, 75))
        else:
            body_top = int(np.min(body_rows))
            body_bottom = int(np.max(body_rows))

        total_range = max(1, wick_bottom - wick_top)
        center_y = (body_top + body_bottom) / 2
        price_level = 1.0 - (center_y / max(1, crop_height - 1))
        inferred_sign = 0.0
        if previous_price_level is not None:
            inferred_sign = 1.0 if price_level >= previous_price_level else -1.0
        previous_price_level = price_level

        raw_points.append(
            CandleFeaturePoint(
                price_level=float(price_level),
                signed_body_ratio=_clamp(inferred_sign * ((body_bottom - body_top) / total_range), -1.0, 1.0),
                upper_wick_ratio=_clamp((body_top - wick_top) / total_range, 0.0, 1.0),
                lower_wick_ratio=_clamp((wick_bottom - body_bottom) / total_range, 0.0, 1.0),
            )
        )
        valid_count += 1

    if valid_count < max(3, target_window_size // 8):
        return []
    return _fill_missing_feature_points(raw_points)


def _detect_monochrome_chart_region(image) -> tuple[int, int, int, int]:
    height, width = image.shape[:2]
    return (
        int(height * 0.20),
        int(height * 0.82),
        int(width * 0.02),
        int(width * 0.94),
    )


def _sparse_monochrome_foreground(cv2, dark_mask, light_mask):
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


def _merge_nearby_bodies(
    bodies: list[tuple[int, int, int, int, bool]]
) -> list[tuple[int, int, int, int, bool]]:
    sorted_bodies = sorted(bodies, key=lambda body: body[0])
    merged: list[tuple[int, int, int, int, bool]] = []
    for body in sorted_bodies:
        if not merged:
            merged.append(body)
            continue
        previous = merged[-1]
        previous_center = previous[0] + previous[2] / 2
        current_center = body[0] + body[2] / 2
        if abs(current_center - previous_center) <= max(previous[2], body[2]):
            merged[-1] = _merge_body(previous, body)
        else:
            merged.append(body)
    return merged


def _merge_body(
    left: tuple[int, int, int, int, bool],
    right: tuple[int, int, int, int, bool],
) -> tuple[int, int, int, int, bool]:
    x1 = min(left[0], right[0])
    y1 = min(left[1], right[1])
    x2 = max(left[0] + left[2], right[0] + right[2])
    y2 = max(left[1] + left[3], right[1] + right[3])
    return x1, y1, x2 - x1, y2 - y1, left[4]


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def _extract_symbol(text: str) -> str | None:
    match = re.search(r"(?<![A-Z0-9])([A-Z]{2,12}USDT)(?![A-Z0-9])", text.upper())
    return match.group(1) if match else None


def _extract_interval(text: str) -> CandleInterval | None:
    match = re.search(r"(?<![A-Za-z0-9])(1h|4h|1d|3d|1w)(?![A-Za-z0-9])", text, flags=re.IGNORECASE)
    if not match:
        return None
    return CandleInterval(match.group(1).lower())


def _extract_date_range(text: str) -> DateRange | None:
    matches = re.findall(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)", text)
    if len(matches) < 2:
        return None
    start = datetime.fromisoformat(matches[0]).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(matches[1]).replace(tzinfo=timezone.utc)
    if end <= start:
        return None
    return DateRange(start_time=start, end_time=end)


def _image_quality_warnings(image_bytes: bytes | None) -> list[WarningMessage]:
    if not image_bytes:
        return []
    dimensions = _detect_image_dimensions(image_bytes)
    if dimensions is None:
        return []
    width, height = dimensions
    if width < 640 or height < 360:
        return [
            WarningMessage(
                code=WarningCode.LOW_IMAGE_QUALITY,
                message=f"image resolution is low: {width}x{height}",
            )
        ]
    return []


def _detect_image_dimensions(image_bytes: bytes) -> tuple[int, int] | None:
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n") and len(image_bytes) >= 24:
        width = int.from_bytes(image_bytes[16:20], "big")
        height = int.from_bytes(image_bytes[20:24], "big")
        return width, height
    if image_bytes.startswith(b"\xff\xd8"):
        return _jpeg_dimensions(image_bytes)
    return None


def _jpeg_dimensions(image_bytes: bytes) -> tuple[int, int] | None:
    index = 2
    while index + 9 < len(image_bytes):
        if image_bytes[index] != 0xFF:
            index += 1
            continue
        marker = image_bytes[index + 1]
        index += 2
        if marker in {0xD8, 0xD9}:
            continue
        if index + 2 > len(image_bytes):
            return None
        length = int.from_bytes(image_bytes[index:index + 2], "big")
        if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
            if index + 7 > len(image_bytes):
                return None
            height = int.from_bytes(image_bytes[index + 3:index + 5], "big")
            width = int.from_bytes(image_bytes[index + 5:index + 7], "big")
            return width, height
        index += length
    return None
