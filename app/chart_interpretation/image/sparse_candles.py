"""Direct body/wick evidence for zoomed charts, before resampling or OCR."""

from dataclasses import dataclass

from app.chart_interpretation.image.candle_masks import (
    dominant_hue_peaks,
    hue_band_mask,
)

_MIN_OBSERVED_CANDLES = 8
_MAX_CANDIDATES = 128
# This path is for broad bodies; dense/monochrome charts retain their existing
# detectors. Relative limits keep the same geometry after image downscaling.
_MIN_BODY_WIDTH_RATIO = 1 / 32
_MAX_BODY_WIDTH_RATIO = 0.08


@dataclass(frozen=True)
class SparseCandleSequence:
    centers: tuple[float, ...]
    pitch: float
    body_widths: tuple[tuple[int, float], ...]

    @property
    def count(self) -> int:
        return round((self.centers[-1] - self.centers[0]) / self.pitch) + 1


def detect_sparse_candle_sequence(cv2, np, image) -> SparseCandleSequence | None:
    """Require repeated rectangular bodies AND centered, directly observed wicks.

    Thin indicator crossings can split a body into fragments. Group fragments
    by their common left/right edges; do not erase long vertical structures,
    since those may be the largest price candles.
    """
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    foreground = cv2.inRange(hsv, np.array([0, 80, 70]), np.array([179, 255, 255]))
    candidates = []
    masks = []
    for hue in dominant_hue_peaks(np, hsv, foreground, max_peaks=4):
        mask = hue_band_mask(
            cv2, np, hsv, hue, radius=4, saturation_floor=80, value_floor=70
        )
        if not 0.0001 < cv2.countNonZero(mask) / mask.size < 0.40:
            continue
        wick_mask = hue_band_mask(
            cv2, np, hsv, hue, radius=9, saturation_floor=45, value_floor=45
        )
        masks.append((hue, mask, wick_mask))
        candidates.extend(
            (*body, hue) for body in _body_wick_candidates(cv2, np, mask, wick_mask)
        )
    sequence = _fit_sequence(np, candidates, image.shape[1])
    if sequence is not None or not 2 <= len(candidates) <= _MAX_CANDIDATES: return sequence  # fmt: skip # noqa: E701

    # JPEG often keeps a one-pixel wick in luminance after its hue disappears.
    # Require a local peak or trough on both sides of the stroke and retry
    # the same geometry on the original colored bodies.
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.int16)
    center = gray[:, 3:-3]
    left = center - gray[:, :-6]
    right = center - gray[:, 6:]
    thin_strokes = np.zeros(image.shape[:2], dtype=np.uint8)
    thin_strokes[:, 3:-3] = 255 * (
        (np.minimum(left, right) >= 16) | (np.maximum(left, right) <= -16)
    )
    # A vertical grid line through a wickless bar also has bilateral contrast.
    # Discard columns carrying that stroke above and below the price bodies.
    quarter = max(1, len(thin_strokes) // 4)
    weak_strokes = (np.minimum(left, right) >= 5) | (np.maximum(left, right) <= -5)
    grid = (np.count_nonzero(weak_strokes[:quarter], axis=0) >= 0.5 * quarter) & (
        np.count_nonzero(weak_strokes[-quarter:], axis=0) >= 0.5 * quarter
    )
    thin_strokes[:, 3:-3][:, grid] = 0
    corroborated = set(candidates)
    for hue, mask, wick_mask in masks:
        extended = cv2.bitwise_or(wick_mask, thin_strokes)
        corroborated.update(
            (*body, hue)
            for body in _body_wick_candidates(cv2, np, mask, extended, finite=True)
        )
    return _fit_sequence(np, corroborated, image.shape[1])


def _body_wick_candidates(
    cv2, np, mask, wick_mask, *, finite=False
) -> list[tuple[float, float, int]]:
    height, width = mask.shape
    body_kernel_width = max(5, 2 * (width // 192) + 1)
    bodies = cv2.morphologyEx(
        mask, cv2.MORPH_OPEN, np.ones((1, body_kernel_width), np.uint8)
    )
    _, _, stats, _ = cv2.connectedComponentsWithStats(bodies, connectivity=8)
    if len(stats) > 4096:
        return []
    groups = []
    for x, y, w, h, area in sorted(stats[1:], key=lambda s: int(s[0])):
        x, y, w, h, area = map(int, (x, y, w, h, area))
        if not (
            max(6, width * _MIN_BODY_WIDTH_RATIO) <= w <= width * _MAX_BODY_WIDTH_RATIO
            and 2 <= h <= height * 0.8
        ):
            continue
        if area / (w * h) < 0.70:
            continue
        for group in groups:
            gx, _, gw, _ = group[0]
            if abs(x - gx) <= max(2, gw * 0.12) and abs(w - gw) <= max(2, gw * 0.20):
                group.append((x, y, w, h))
                break
        else:
            groups.append([(x, y, w, h)])
            if len(groups) > _MAX_CANDIDATES:
                return []
    candidates = []
    for group in groups:
        x = round(float(np.median([b[0] for b in group])))
        w = round(float(np.median([b[2] for b in group])))
        top = min(b[1] for b in group)
        bottom = max(b[1] + b[3] for b in group)
        # Disjoint bars far apart in the same column are not one candle.
        spans = sorted((b[1], b[1] + b[3]) for b in group)
        if any(
            right[0] - left[1] > max(8, w * 0.35)
            for left, right in zip(spans, spans[1:], strict=False)
        ):
            continue
        extension = max(8, min(height // 3, (bottom - top) * 3))
        narrow_rows = []
        for start, stop, step in (
            (top - 1, max(-1, top - extension), -1),
            (bottom, min(height, bottom + extension), 1),
        ):
            gaps = 0
            side_rows = []
            for row in range(start, stop, step):
                columns = np.flatnonzero(wick_mask[row, x : x + w])
                centered = 0 < len(columns) <= w * 0.45 and abs(
                    float(np.median(columns)) - (w - 1) / 2
                ) <= max(1.5, w * 0.15)
                if not centered:
                    gaps += 1
                    if gaps > 2:
                        break
                    continue
                gaps = 0
                side_rows.append(row)
            # A grayscale grid through a rectangle has no visible wick endpoint.
            if not finite or gaps > 2: narrow_rows.extend(side_rows)  # fmt: skip # noqa: E701
        if len(narrow_rows) < max(2, w * 0.10):
            continue
        candidates.append((x + (w - 1) / 2, (top + bottom) / 2, w))
    return candidates


def _fit_sequence(np, candidates, width) -> SparseCandleSequence | None:
    if not _MIN_OBSERVED_CANDLES <= len(candidates) <= _MAX_CANDIDATES:
        return None
    values = np.asarray(sorted(candidates))
    best = None
    for anchor in values:
        compatible = values[
            np.abs(values[:, 2] - anchor[2]) <= max(2, anchor[2] * 0.25)
        ]
        for pitch in np.diff(compatible[:, 0]):
            if not anchor[2] * 1.02 <= pitch <= anchor[2] * 2.5:
                continue
            steps = (compatible[:, 0] - anchor[0]) / pitch
            run = compatible[np.abs(steps - np.round(steps)) <= 0.12]
            _, indices = np.unique(
                np.round((run[:, 0] - anchor[0]) / pitch), return_index=True
            )
            run = run[np.sort(indices)]
            if len(run) < _MIN_OBSERVED_CANDLES or np.ptp(run[:, 0]) < width * 0.3:
                continue
            if np.ptp(run[:, 1]) < max(8, anchor[2] * 2):
                continue
            count = round(np.ptp(run[:, 0]) / pitch) + 1
            # Missing/doji/overlaid slots may be interpolated only after at
            # least eight distinct body+wick observations cover half the run.
            if len(run) / count < 0.50:
                continue
            if best is None or len(run) > len(best.centers):
                best = SparseCandleSequence(
                    tuple(float(x) for x in run[:, 0]),
                    float(pitch),
                    tuple(
                        (int(hue), float(np.median(run[run[:, 3] == hue, 2])))
                        for hue in np.unique(run[:, 3])
                    ),
                )
    return best
