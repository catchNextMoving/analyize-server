from app.chart_interpretation.metadata.chart_metadata_types import OcrTextCandidate
from app.shared.enums import CandleInterval


def selected_mobile_timeframe_candidate(cv2, np, image) -> OcrTextCandidate | None:
    """Recognizes the green selected daily/weekly tab used by Korean mobile stock charts."""
    height, width = image.shape[:2]
    if height / max(1, width) < 1.4:
        return None
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    green_mask = cv2.inRange(hsv, (30, 60, 70), (90, 255, 255))
    green_mask[: int(height * 0.20), :] = 0
    green_mask[int(height * 0.40) :, :] = 0
    component_count, _labels, stats, centroids = cv2.connectedComponentsWithStats(
        green_mask, connectivity=8
    )
    candidates: list[tuple[int, int, int, int, int, float, float]] = []
    for label in range(1, component_count):
        x, y, component_width, component_height, area = (
            int(value) for value in stats[label]
        )
        center_x, center_y = (float(value) for value in centroids[label])
        if not (width * 0.05 <= component_width <= width * 0.18):
            continue
        if not (height * 0.02 <= component_height <= height * 0.08):
            continue
        if area < component_width * component_height * 0.55:
            continue
        candidates.append(
            (x, y, component_width, component_height, area, center_x, center_y)
        )
    if not candidates:
        return None

    x, y, component_width, component_height, _area, center_x, _center_y = max(
        candidates,
        key=lambda item: item[4],
    )
    center_ratio = center_x / width
    if 0.18 <= center_ratio < 0.30:
        interval = CandleInterval.ONE_DAY
    elif 0.30 <= center_ratio < 0.40:
        interval = CandleInterval.ONE_WEEK
    else:
        return None
    return OcrTextCandidate(
        text=interval.value,
        confidence=0.80,
        box=(
            (float(x), float(y)),
            (float(x + component_width), float(y)),
            (float(x + component_width), float(y + component_height)),
            (float(x), float(y + component_height)),
        ),
    )


__all__ = ["selected_mobile_timeframe_candidate"]
