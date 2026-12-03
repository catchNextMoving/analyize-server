from app.chart_interpretation.metadata.chart_metadata_types import OcrTextCandidate
from app.shared.enums import CandleInterval


def text_after_pair_switch_icon(cv2, np, image, candidate):
    """Isolate ticker lettering when the OCR box also contains a three-bar switch icon."""
    xs, ys = zip(*candidate.box, strict=True)
    left, top = max(0, int(min(xs))), max(0, int(min(ys)))
    region = image[top : int(max(ys)) + 1, left : int(max(xs)) + 1]
    if region.size == 0: return None  # fmt: skip # noqa: E701
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    background = float(np.median(gray))
    ink = np.abs(gray.astype(float) - background) > 55
    columns = np.flatnonzero(ink.any(axis=0))
    if len(columns) < 2: return None  # fmt: skip # noqa: E701
    breaks = np.flatnonzero(np.diff(columns) > 1)
    if not len(breaks): return None  # fmt: skip # noqa: E701
    end = columns[breaks[0]]
    icon = ink[:, columns[0] : end + 1]
    rows = np.flatnonzero(icon.any(axis=1))
    bands = np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)
    if len(bands) != 3 or icon.shape[1] < 7: return None  # fmt: skip # noqa: E701
    height = rows[-1] - rows[0] + 1
    if not 0.75 * height <= icon.shape[1] <= 1.8 * height: return None  # fmt: skip # noqa: E701
    if any(icon[band].sum(axis=1).max() < icon.shape[1] * .75 for band in (bands[0], bands[2])): return None  # fmt: skip # noqa: E701
    # A separated triangle and dash in the middle distinguish the control from a letter.
    middle = icon[bands[1]].any(axis=0)
    if not np.any(~middle[np.flatnonzero(middle)[0] : np.flatnonzero(middle)[-1]]): return None  # fmt: skip # noqa: E701
    return region[:, end + 1 :]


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
