"""Conservative pixel-only admission check, independent of supplied metadata.

Images without sufficient candle evidence request a replacement image.
"""

import logging
from dataclasses import dataclass
from enum import StrEnum

from app.chart_interpretation.image.candle_masks import detect_candle_color_masks
from app.chart_interpretation.image.chart_region import detect_chart_region
from app.chart_interpretation.image.sparse_candles import detect_sparse_candle_sequence
from app.core.deadline import current_request_id
from app.core.monitoring import observed_stage

logger = logging.getLogger(__name__)


class ChartImageKind(StrEnum):
    CANDLESTICK = "candlestick"
    REPLACEMENT_REQUIRED = "replacement_required"
    UNREADABLE = "unreadable"
    FAILED = "failed"


@dataclass(frozen=True)
class ChartImageValidation:
    kind: ChartImageKind


class LocalChartImageValidator:
    @observed_stage("image_validation")
    def validate(self, image_bytes: bytes) -> ChartImageValidation:
        try:
            return ChartImageValidation(self._classify(image_bytes))
        except Exception as exc:
            logger.warning(
                "Local chart image validation failed",
                extra={
                    "request_id": current_request_id(),
                    "failure_stage": "image_validation",
                    "error_type": type(exc).__name__,
                },
            )
            return ChartImageValidation(ChartImageKind.FAILED)

    def _classify(self, image_bytes: bytes) -> ChartImageKind:
        if not image_bytes:
            return ChartImageKind.UNREADABLE
        import cv2
        import numpy as np

        image = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            return ChartImageKind.UNREADABLE
        height, width = image.shape[:2]
        if min(height, width) < 48:
            return ChartImageKind.REPLACEMENT_REQUIRED
        # Bound component work without enlarging small candle bodies.
        if max(height, width) > 2400:
            scale = 2400 / max(height, width)
            image = cv2.resize(
                image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA
            )
        if _contains_candles(cv2, np, image): return ChartImageKind.CANDLESTICK  # fmt: skip # noqa: E701
        if height > width * 1.4:
            # Market summaries and order controls can occupy both ends of a
            # portrait capture. Re-evaluate the plot with those panels excluded.
            h = image.shape[0]
            if _contains_candles(cv2, np, image[int(h * 0.19) : int(h * 0.68)]):  # fmt: skip # noqa: E701
                return ChartImageKind.CANDLESTICK
        # A wrong panel crop can cut through the wicks. Require observed
        # bodies with wicks in both colors before searching a wider area.
        if _colored_wick_sequence(cv2, np, image): return ChartImageKind.CANDLESTICK  # fmt: skip # noqa: E701
        return ChartImageKind.REPLACEMENT_REQUIRED


def _colored_wick_sequence(cv2, np, image) -> bool:
    height, width = image.shape[:2]
    hsv = cv2.cvtColor(
        image[int(height * 0.12) : int(height * 0.90)], cv2.COLOR_BGR2HSV
    )
    red = cv2.bitwise_or(
        cv2.inRange(hsv, (0, 45, 25), (12, 255, 255)),
        cv2.inRange(hsv, (155, 45, 25), (179, 255, 255)),
    )
    red_bodies = _wicked_bodies(cv2, np, red)
    if not 3 <= len(red_bodies) <= 256: return False  # fmt: skip # noqa: E701
    for low, high in [(35, 95), (96, 130)]:
        mask = cv2.inRange(hsv, (low, 45, 25), (high, 255, 255))
        other_bodies = _wicked_bodies(cv2, np, mask)
        if 3 <= len(other_bodies) <= 256 and _has_candle_sequence(
            np, red_bodies + other_bodies, width
        ):
            return True
    return False


def _contains_candles(cv2, np, image) -> bool:
    region = detect_chart_region(cv2, np, image, 48)
    y0, y1, x0, x1 = region.region.as_tuple()
    image = image[y0:y1, x0:x1]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    masks = detect_candle_color_masks(cv2, np, hsv, 48).masks
    if not region.is_fallback and _dense_candle_evidence(cv2, np, masks):
        return True
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    masks = [*masks, cv2.inRange(gray, 0, 100), cv2.inRange(gray, 155, 255)]
    candidates = []
    for mask in masks:
        density = cv2.countNonZero(mask) / mask.size
        if 0.0001 < density < 0.40:
            candidates.extend(_wicked_bodies(cv2, np, mask))
    if _has_candle_sequence(np, candidates, image.shape[1]):
        return True
    return detect_sparse_candle_sequence(cv2, np, image) is not None


def _wicked_bodies(cv2, np, mask) -> list[tuple[float, float, float]]:
    """Require a narrow centered wick attached to a rectangular body.

    Colored pixels, bars, text, and regular spacing alone are insufficient.
    """
    height, width = mask.shape
    horizontal = cv2.morphologyEx(
        mask, cv2.MORPH_OPEN, np.ones((1, max(40, width // 12)), np.uint8)
    )
    vertical = cv2.morphologyEx(
        mask, cv2.MORPH_OPEN, np.ones((max(80, height // 2), 1), np.uint8)
    )
    mask = cv2.subtract(mask, cv2.bitwise_or(horizontal, vertical))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    candidates = []
    for index in range(1, count):
        x, y, w, h, area = (int(value) for value in stats[index])
        if not (3 <= w <= min(60, width * 0.06) and 8 <= h <= height * 0.6):
            continue
        if h < w or area < 12:
            continue
        component = labels[y : y + h, x : x + w] == index
        # Filling holes supports both hollow and filled candle bodies.
        contours, _ = cv2.findContours(
            component.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        filled = np.zeros((h, w), np.uint8)
        cv2.drawContours(filled, contours, -1, 1, cv2.FILLED)
        row_widths = filled.sum(axis=1)
        body_rows = np.flatnonzero(row_widths >= w * 0.75)
        if len(body_rows) < 3:
            continue
        top, bottom = int(body_rows[0]), int(body_rows[-1])
        if len(body_rows) / (bottom - top + 1) < 0.8:
            continue
        wick_rows = np.concatenate((np.arange(top), np.arange(bottom + 1, h)))
        narrow = wick_rows[
            (row_widths[wick_rows] > 0) & (row_widths[wick_rows] <= w * 0.55)
        ]
        if len(narrow) < max(2, h * 0.12):
            continue
        _, wick_x = np.where(filled[narrow] > 0)
        if abs(float(np.median(wick_x)) - (w - 1) / 2) > max(1, w * 0.2):
            continue
        candidates.append((x + w / 2, y + (top + bottom) / 2, float(w)))
    return candidates


def _has_candle_sequence(np, candidates, image_width: int) -> bool:
    ordered = []
    for candidate in sorted(candidates):
        if ordered and candidate[0] - ordered[-1][0] < max(2, candidate[2] / 2):
            continue
        ordered.append(candidate)
    # Bound lattice fitting on adversarial/text-heavy images.
    if not 8 <= len(ordered) <= 256:
        return False
    values = np.asarray(ordered)
    # Missing/overlaid bodies may leave integer multiples of the candle pitch.
    # Require eight actual wicked bodies spanning a substantial plot area.
    for anchor in values:
        compatible = values[np.abs(values[:, 2] - anchor[2]) <= max(2, anchor[2] * 0.5)]
        for distance in np.diff(compatible[:, 0]):
            for divisor in (1, 2, 3):
                pitch = distance / divisor
                if not anchor[2] <= pitch <= anchor[2] * 6:
                    continue
                steps = (compatible[:, 0] - anchor[0]) / pitch
                run = compatible[np.abs(steps - np.round(steps)) <= 0.18]
                if (
                    len(run) >= 8
                    and np.ptp(run[:, 0]) >= image_width * 0.3
                    and np.ptp(run[:, 1]) >= max(8, anchor[2] * 2)
                ):
                    return True
    return False


def _dense_candle_evidence(cv2, np, masks) -> bool:
    # At one to three pixels per body, body/wick separation is unavailable.
    # Require many tall components in BOTH candle colors in an identified
    # plot, with varying bottoms (volume bars share a baseline).
    groups = []
    for mask in masks:
        _, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        group = [
            (x + w / 2, y + h)
            for x, y, w, h, _ in stats[1:]
            if 1 <= w <= 3 and h >= max(4, 3 * w)
        ]
        groups.append(group)
    if len(groups) < 2 or any(len(group) < 6 for group in groups):
        return False
    points = np.asarray([point for group in groups for point in group])
    height, width = masks[0].shape
    return bool(
        len(points) >= 24
        and np.ptp(points[:, 0]) >= width * 0.45
        and np.percentile(points[:, 1], 75) - np.percentile(points[:, 1], 25)
        >= height * 0.1
    )
