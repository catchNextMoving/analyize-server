from __future__ import annotations

from dataclasses import dataclass

from app.chart_interpretation.image.candle_masks import (
    clean_candle_component_mask,
    combine_masks,
    detect_candle_color_masks,
    remove_horizontal_overlay_lines,
)
from app.chart_interpretation.image.candle_sequence import detect_candle_sequence
from app.chart_interpretation.image.sparse_candles import detect_sparse_candle_sequence

_MIN_PANEL_GAP_HEIGHT_RATIO = 0.03
_PANEL_GAP_SEARCH_START_RATIO = 0.45
_PANEL_GAP_SEARCH_END_RATIO = 0.90
_PANEL_EVIDENCE_HEIGHT_RATIO = 0.03


@dataclass(frozen=True)
class ChartRegion:
    y_start: int
    y_end: int
    x_start: int
    x_end: int

    @property
    def height(self) -> int:
        return max(0, self.y_end - self.y_start)

    @property
    def width(self) -> int:
        return max(0, self.x_end - self.x_start)

    def as_tuple(self) -> tuple[int, int, int, int]:
        return self.y_start, self.y_end, self.x_start, self.x_end


@dataclass(frozen=True)
class ChartRegionDetection:
    region: ChartRegion
    confidence: float
    method: str

    @property
    def is_fallback(self) -> bool:
        return self.method == "layout_fallback"


def detect_chart_region(
    cv2, np, image, target_window_size: int, read_full_frame=None
) -> ChartRegionDetection:
    detected = _detect_layout_region(cv2, np, image, target_window_size)
    height, width = image.shape[:2]
    if (
        height > 1.25 * width
        or detected.region.height >= 0.90 * height
        or max(height, width) > 2400
    ):
        return detected
    # A price-only screenshot can have a wide blank band around a sharp move.
    # Override the layout crop only if it cuts off identifiable price candles.
    sequence = (
        read_full_frame()
        if read_full_frame is not None
        else detect_candle_sequence(cv2, np, image, None)
    )
    if sequence is None or sequence.pitch < 3: return detected  # fmt: skip # noqa: E701
    visible = [c for c in sequence.candles if c is not None]
    if (
        len(visible) < max(24, 0.90 * sequence.count)
        or visible[-1].x - visible[0].x < 0.48 * width
    ):
        return detected
    outside = sum(
        c.body_bottom < detected.region.y_start or c.body_top >= detected.region.y_end
        for c in visible
    )
    if outside < max(4, 0.10 * len(visible)): return detected  # fmt: skip # noqa: E701
    span = max(c.low for c in visible) - min(c.high for c in visible)
    centers = [(c.body_top + c.body_bottom) / 2 for c in visible]
    if span < 0.45 * height or max(centers) - min(centers) < 0.45 * span: return detected  # fmt: skip # noqa: E701
    wick_count = sum(
        c.body_top - c.high >= 2 or c.low - c.body_bottom >= 2 for c in visible
    )
    if wick_count < max(8, 0.06 * len(visible)): return detected  # fmt: skip # noqa: E701
    # A shared lower edge is characteristic of a volume histogram.
    # Compression can move the colored edge of histogram bars by a pixel.
    # A stepped baseline still holds while the heights of adjacent bars vary.
    level_bottoms = np.abs(np.diff([c.body_bottom for c in visible])) <= 2
    varying_tops = np.abs(np.diff([c.body_top for c in visible])) >= 6
    if level_bottoms.mean() >= 0.75 and (level_bottoms & varying_tops).mean() >= 0.5: return detected  # fmt: skip # noqa: E701
    _, low_counts = np.unique([c.low for c in visible], return_counts=True)
    if max(low_counts) > 0.25 * len(visible): return detected  # fmt: skip # noqa: E701
    return ChartRegionDetection(
        ChartRegion(0, height, 0, width), 0.85, "observed_candle_panel"
    )


def _detect_layout_region(
    cv2, np, image, target_window_size: int
) -> ChartRegionDetection:
    height, width = image.shape[:2]
    grid_region = _detect_grid_price_panel(cv2, np, image)
    if grid_region is not None:
        return _refine_price_volume_split(
            cv2,
            np,
            image,
            grid_region,
            target_window_size,
        )

    color_region = _detect_colored_content_region(cv2, np, image, target_window_size)
    if color_region is not None:
        color_region = _refine_price_volume_split(
            cv2, np, image, color_region, target_window_size
        )
        # Dense rows can remove the short candles of a zoomed chart from the
        # color extent, leaving only its tall breakout. Recover the wider
        # panel only when it contains an independently confirmed candle lattice.
        if height / max(1, width) >= 1.4:
            wider = _refine_price_volume_split(
                cv2,
                np,
                image,
                ChartRegionDetection(
                    _fallback_chart_region(height, width), 0.55, "layout_fallback"
                ),
                target_window_size,
            )
            y0, y1, x0, x1 = wider.region.as_tuple()
            sequence = detect_sparse_candle_sequence(cv2, np, image[y0:y1, x0:x1])
            if sequence is not None:
                cy0, cy1, cx0, cx1 = color_region.region.as_tuple()
                selected = detect_sparse_candle_sequence(
                    cv2, np, image[cy0:cy1, cx0:cx1]
                )
                if (
                    selected is None
                    or len(selected.centers) < len(sequence.centers) * 0.8
                ):
                    return ChartRegionDetection(
                        wider.region,
                        max(0.78, wider.confidence),
                        wider.method
                        if not wider.is_fallback
                        else "sparse_candle_panel",
                    )
        return color_region

    fallback_region = ChartRegionDetection(
        region=_fallback_chart_region(height, width),
        confidence=0.55,
        method="layout_fallback",
    )
    return _refine_price_volume_split(
        cv2,
        np,
        image,
        fallback_region,
        target_window_size,
    )


def _refine_price_volume_split(
    cv2,
    np,
    image,
    detection: ChartRegionDetection,
    target_window_size: int,
) -> ChartRegionDetection:
    y_start, y_end, x_start, x_end = detection.region.as_tuple()
    crop = image[y_start:y_end, x_start:x_end]
    if crop.size == 0:
        return detection

    crop_height, crop_width = crop.shape[:2]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    selection = detect_candle_color_masks(cv2, np, hsv, target_window_size)
    masks = [
        clean_candle_component_mask(
            cv2,
            np,
            remove_horizontal_overlay_lines(cv2, np, mask),
            target_window_size,
        )
        for mask in selection.masks
    ]
    combined = combine_masks(cv2, np, masks, crop_height, crop_width)

    def isolates_sparse_candles(split):
        return (
            detect_sparse_candle_sequence(cv2, np, crop[:split]) is not None
            and detect_sparse_candle_sequence(cv2, np, crop) is None
        )

    split_row = _price_volume_split_row(np, combined, isolates_sparse_candles)
    if split_row is None:
        return detection

    refined_y_end = y_start + split_row
    if refined_y_end <= y_start or refined_y_end >= y_end:
        return detection
    return ChartRegionDetection(
        region=ChartRegion(
            y_start=y_start,
            y_end=refined_y_end,
            x_start=x_start,
            x_end=x_end,
        ),
        confidence=max(0.78, detection.confidence),
        method="price_volume_split",
    )


def _price_volume_split_row(
    np, candle_mask, isolates_sparse_candles=None
) -> int | None:
    if candle_mask.size == 0:
        return None
    height, width = candle_mask.shape[:2]
    minimum_gap_height = max(12, int(height * _MIN_PANEL_GAP_HEIGHT_RATIO))
    minimum_evidence_rows = max(
        8,
        int(height * _PANEL_EVIDENCE_HEIGHT_RATIO),
    )
    active_threshold = max(2, int(width * 0.002))
    active_rows = np.sum(candle_mask > 0, axis=1) >= active_threshold
    search_start = int(height * _PANEL_GAP_SEARCH_START_RATIO)
    search_end = int(height * _PANEL_GAP_SEARCH_END_RATIO)

    gaps: list[tuple[int, int]] = []
    gap_start: int | None = None
    for row in range(search_start, min(height, search_end + 1)):
        if not active_rows[row] and gap_start is None:
            gap_start = row
            continue
        if active_rows[row] and gap_start is not None:
            gaps.append((gap_start, row))
            gap_start = None
    if gap_start is not None:
        gaps.append((gap_start, min(height, search_end + 1)))

    candidates: list[tuple[int, int]] = []
    evidence_window = max(1, int(height * 0.30))
    for start, end in gaps:
        gap_height = end - start
        if gap_height < minimum_gap_height:
            continue
        upper_start = max(0, start - evidence_window)
        lower_end = min(height, end + evidence_window)
        upper_evidence = int(np.count_nonzero(active_rows[upper_start:start]))
        lower_evidence = int(np.count_nonzero(active_rows[end:lower_end]))
        if (
            upper_evidence < minimum_evidence_rows
            or lower_evidence < minimum_evidence_rows
        ):
            continue
        candidates.append((start, end))

    for start, end in sorted(candidates, key=lambda gap: gap[1] - gap[0], reverse=True):
        margin = min(max(4, int(height * 0.015)), max(4, (end - start) // 4))
        split = min(height, start + margin)
        if _has_volume_baseline(np, candle_mask, active_rows, end, minimum_gap_height): return split  # fmt: skip # noqa: E701
        # A clipped or compressed volume panel may lose its visible baseline.
        if isolates_sparse_candles is not None and isolates_sparse_candles(split): return split  # fmt: skip # noqa: E701
    return None


def _has_volume_baseline(np, mask, active_rows, first, minimum_gap):
    # A steep price move can leave two vertically separated groups of candles.
    # Unlike those candles, volume bars end along a common horizontal baseline.
    rows = np.flatnonzero(active_rows[first:]) + first
    if not len(rows): return False  # fmt: skip # noqa: E701
    gaps = np.flatnonzero(np.diff(rows) > minimum_gap)
    last = rows[gaps[0]] if len(gaps) else rows[-1]
    panel = mask[first : last + 1] > 0
    occupied = panel.any(axis=0)
    bottoms = len(panel) - 1 - np.argmax(panel[::-1, occupied], axis=0)
    histogram = np.bincount(bottoms, minlength=len(panel))
    tolerance = max(1, round(len(mask) * 0.002))
    lower_half = histogram[len(panel) // 2 :]
    aligned = np.convolve(lower_half, np.ones(2 * tolerance + 1), mode="full").max()
    return aligned >= len(bottoms) / 3


def _detect_grid_price_panel(cv2, np, image) -> ChartRegionDetection | None:
    height, width = image.shape[:2]
    if height / max(1, width) < 1.2:
        return None

    search_y_start = int(height * 0.20)
    search_y_end = int(height * 0.82)
    search_x_end = int(width * 0.90)
    search_crop = image[search_y_start:search_y_end, :search_x_end]
    if search_crop.size == 0:
        return None

    gray = cv2.cvtColor(search_crop, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 30, 100)
    vertical_kernel_height = max(24, int(height * 0.18))
    vertical_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (1, vertical_kernel_height)
    )
    vertical_segments = cv2.morphologyEx(edges, cv2.MORPH_OPEN, vertical_kernel)
    component_count, _labels, stats, _ = cv2.connectedComponentsWithStats(
        vertical_segments, connectivity=8
    )

    minimum_line_height = max(20, int(height * 0.15))
    maximum_line_width = max(6, int(width * 0.018))
    lines: list[tuple[int, int, int, int]] = []
    for label in range(1, component_count):
        x, y, line_width, line_height, _area = stats[label]
        if line_height < minimum_line_height or line_width > maximum_line_width:
            continue
        lines.append(
            (int(x), int(y + search_y_start), int(line_width), int(line_height))
        )

    clustered_lines = _cluster_vertical_lines(lines, width)
    if len(clustered_lines) < 3:
        return None

    y_start = min(line[1] for line in clustered_lines)
    y_end = max(line[1] + line[3] for line in clustered_lines)
    if y_end - y_start < height * 0.25:
        return None
    if y_start < height * 0.20 or y_start > height * 0.52:
        return None
    if y_end < height * 0.55 or y_end > height * 0.82:
        return None

    x_start = max(0, min(line[0] for line in clustered_lines) - int(width * 0.02))
    x_end = min(
        int(width * 0.94),
        max(line[0] + line[2] for line in clustered_lines) + int(width * 0.03),
    )
    if x_end - x_start < width * 0.55:
        return None

    confidence = min(0.98, 0.76 + (len(clustered_lines) * 0.04))
    return ChartRegionDetection(
        region=ChartRegion(
            y_start=max(0, y_start - 2),
            y_end=min(height, y_end + 2),
            x_start=x_start,
            x_end=x_end,
        ),
        confidence=confidence,
        method="grid_price_panel",
    )


def _cluster_vertical_lines(
    lines: list[tuple[int, int, int, int]],
    image_width: int,
) -> list[tuple[int, int, int, int]]:
    if not lines:
        return []
    merge_distance = max(3, int(image_width * 0.008))
    clusters: list[list[tuple[int, int, int, int]]] = []
    for line in sorted(lines, key=lambda item: item[0] + (item[2] / 2)):
        center_x = line[0] + (line[2] / 2)
        if not clusters:
            clusters.append([line])
            continue
        previous_center = sum(item[0] + (item[2] / 2) for item in clusters[-1]) / len(
            clusters[-1]
        )
        if center_x - previous_center <= merge_distance:
            clusters[-1].append(line)
        else:
            clusters.append([line])

    representatives: list[tuple[int, int, int, int]] = []
    for cluster in clusters:
        representatives.append(max(cluster, key=lambda item: item[3]))
    return representatives


def _detect_colored_content_region(
    cv2, np, image, target_window_size: int
) -> ChartRegionDetection | None:
    height, width = image.shape[:2]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    candle_mask = cv2.inRange(
        hsv,
        np.array([0, 20, 20]),
        np.array([179, 255, 255]),
    )
    candle_mask[: int(height * 0.05), :] = 0
    candle_mask[int(height * 0.90) :, :] = 0
    candle_mask[:, int(width * 0.94) :] = 0
    candle_mask = _remove_horizontal_lines(cv2, np, candle_mask)
    candle_mask = _clean_region_components(cv2, np, candle_mask, target_window_size)
    ys, xs = np.where(candle_mask > 0)
    if len(xs) < max(20, target_window_size // 2):
        return None

    x_min = int(np.percentile(xs, 1))
    x_max = int(np.percentile(xs, 99))
    y_min = int(np.percentile(ys, 1))
    y_max = int(np.percentile(ys, 99))
    if x_max - x_min < width * 0.20 or y_max - y_min < height * 0.10:
        return None
    if _is_unreasonable_chart_region(height, width, y_min, y_max):
        return None

    x_margin = max(4, int((x_max - x_min) * 0.04))
    y_margin = max(4, int((y_max - y_min) * 0.10))
    return ChartRegionDetection(
        region=ChartRegion(
            y_start=max(0, y_min - y_margin),
            y_end=min(height, y_max + y_margin + 1),
            x_start=max(0, x_min - x_margin),
            x_end=min(width, x_max + x_margin + 1),
        ),
        confidence=0.82,
        method="colored_content",
    )


def _clean_region_components(cv2, np, mask, target_window_size: int):
    component_count, labels, stats, _ = cv2.connectedComponentsWithStats(
        mask, connectivity=8
    )
    cleaned = np.zeros_like(mask)
    max_component_width = max(8, mask.shape[1] // max(8, target_window_size // 2))
    for label in range(1, component_count):
        x, _y, component_width, component_height, area = stats[label]
        if area < 2:
            continue
        density = area / max(1, component_width * component_height)
        if component_width > max_component_width and density < 0.22:
            continue
        if (
            component_width > max_component_width * 2
            and density < 0.30
            and component_width > component_height
        ):
            continue
        if component_height <= 3 and component_width > component_height * 2:
            continue
        if (
            component_width > max_component_width
            and component_width > component_height * 2
        ):
            continue
        if x == 0 and component_width > max_component_width:
            continue
        cleaned[labels == label] = 255
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, 2))
    return cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, kernel)


def _remove_horizontal_lines(cv2, np, mask):
    if mask.size == 0:
        return mask
    cleaned = mask.copy()
    height, width = mask.shape[:2]
    horizontal_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (max(16, int(width * 0.08)), 1)
    )
    horizontal_segments = cv2.morphologyEx(mask, cv2.MORPH_OPEN, horizontal_kernel)
    if cv2.countNonZero(horizontal_segments) > 0:
        removal_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        horizontal_segments = cv2.dilate(
            horizontal_segments, removal_kernel, iterations=1
        )
        cleaned[horizontal_segments > 0] = 0

    row_counts = np.sum(mask > 0, axis=1)
    for row in np.where(row_counts > width * 0.18)[0]:
        y_start = max(0, int(row) - 6)
        y_end = min(height, int(row) + 7)
        cleaned[y_start:y_end, :] = 0
    return cleaned


def _fallback_chart_region(height: int, width: int) -> ChartRegion:
    if height / max(1, width) >= 1.4:
        return ChartRegion(
            y_start=int(height * 0.30),
            y_end=int(height * 0.74),
            x_start=0,
            x_end=int(width * 0.90),
        )
    return ChartRegion(
        y_start=int(height * 0.34),
        y_end=int(height * 0.69),
        x_start=int(width * 0.02),
        x_end=int(width * 0.86),
    )


def _is_unreasonable_chart_region(
    height: int, width: int, y_min: int, y_max: int
) -> bool:
    if height / max(1, width) < 1.4:
        return False
    region_height = y_max - y_min
    return (
        region_height > height * 0.48 or y_min < height * 0.25 or y_max > height * 0.76
    )
