"""Read isolated candle bodies and attached wicks on a regular horizontal axis."""

from collections import Counter
from dataclasses import replace

from app.chart_interpretation.image.candle_sequence import CandleSequence, PixelCandle


def detect_regular_candles(cv2, np, image) -> CandleSequence | None:
    height, width = image.shape[:2]
    if min(height, width) < 48 or max(height, width) > 2400: return None  # fmt: skip # noqa: E701
    sequence = _read_panel(cv2, np, image)
    if sequence is not None: return sequence  # fmt: skip # noqa: E701
    sequence = _read_padded_chart(cv2, np, image)
    if sequence is not None: return sequence  # fmt: skip # noqa: E701
    return _read_beside_detached_guide(cv2, np, image)


def _read_beside_detached_guide(cv2, np, image) -> CandleSequence | None:
    """Isolate a padded price plot only when a separate straight stroke spans the canvas."""
    height, width = image.shape[:2]
    if width <= height: return None  # fmt: skip # noqa: E701
    corner = image[0, -1].astype(int)
    sequence = _read_guide_on_background(cv2, np, image, corner)
    if sequence is not None: return sequence  # fmt: skip # noqa: E701
    # A guide near the corner can shift the reference color by a few JPEG levels.
    patches = np.stack((image[:8, :8], image[-8:, :8], image[-8:, -8:], image[:8, -8:]))
    colors = np.median(patches, axis=(1, 2))
    background = np.rint(np.median(colors, axis=0)).astype(int)
    difference = np.abs(background - corner).max()
    if not 4 < difference <= 14: return None  # fmt: skip # noqa: E701
    if np.count_nonzero(np.abs(colors - background).max(axis=1) <= 2) < 3: return None  # fmt: skip # noqa: E701
    return _read_guide_on_background(cv2, np, image, background)


def _read_guide_on_background(cv2, np, image, background) -> CandleSequence | None:
    height = image.shape[0]
    lower, upper = (background - 14).clip(0, 255), (background + 14).clip(0, 255)
    # A full-width guide must be visible in both edge columns.
    for edge in (image[:, :1], image[:, -1:]):
        if cv2.inRange(edge, lower, upper).all(): return None  # fmt: skip # noqa: E701
    ink = cv2.inRange(image, lower, upper) == 0
    rows = np.flatnonzero(ink.any(axis=1))
    breaks = np.flatnonzero(np.diff(rows) > 14)
    if len(breaks) != 1: return None  # fmt: skip # noqa: E701
    first, second = np.split(rows, [int(breaks[0]) + 1])
    guide, chart = sorted((first, second), key=len)
    if guide[-1] - guide[0] + 1 > height * 0.10 or len(chart) < 48: return None  # fmt: skip # noqa: E701
    # The band may slope slightly. Inspect every column for a single thin stroke.
    band = ink[guide[0] : guide[-1] + 1]
    if _straight_guide_center(np, band) is None:
        region = image[guide[0] : guide[-1] + 1]
        if not _has_single_guide_core(cv2, np, region, background, band): return None  # fmt: skip # noqa: E701
    # Copy only after identifying the blank separator. Every price pixel stays intact.
    isolated = image.copy()
    if guide[0] < chart[0]: isolated[:(int(guide[-1]) + int(chart[0])) // 2] = background  # fmt: skip # noqa: E701
    else: isolated[(int(chart[-1]) + int(guide[0])) // 2:] = background  # fmt: skip # noqa: E701
    sequence = _read_padded_chart(cv2, np, isolated)
    if sequence and _has_narrow_price_wicks(cv2, np, isolated, sequence): return sequence  # fmt: skip # noqa: E701
    return None


def _straight_guide_center(np, band):
    counts = band.sum(axis=0)
    if counts.min() == 0 or counts.max() > 9: return None  # fmt: skip # noqa: E701
    thickness = band.shape[0] - band[::-1].argmax(axis=0) - band.argmax(axis=0)
    if thickness.max() > 9 or (thickness - counts).max() > 1: return None  # fmt: skip # noqa: E701
    ys = np.arange(band.shape[0])[:, None]
    centers = (band * ys).sum(axis=0) / counts
    xs = np.arange(band.shape[1])
    slope, offset = np.polyfit(xs, centers, 1)
    fitted = slope * xs + offset
    if abs(slope) > 0.10 or np.max(abs(centers - fitted)) > 2: return None  # fmt: skip # noqa: E701
    return fitted


def _has_single_guide_core(cv2, np, region, background, band) -> bool:
    # Compression can leave faint disconnected pixels around an otherwise thin stroke.
    lower, upper = (background - 28).clip(0, 255), (background + 28).clip(0, 255)
    core = cv2.inRange(region, lower, upper) == 0
    center = _straight_guide_center(np, core)
    if center is None: return False  # fmt: skip # noqa: E701
    distance = np.abs(np.arange(len(core))[:, None] - center)
    radius = np.max(np.where(core, distance, 0), axis=0)
    # A small annotation can share the fitted center but extend beyond normal stroke width.
    if radius.max() > np.median(radius) + 1: return False  # fmt: skip # noqa: E701
    if np.any(band & (distance > 9)): return False  # fmt: skip # noqa: E701
    return np.mean(np.any(band & (distance > 4.5), axis=0)) <= 0.10


def _has_narrow_price_wicks(cv2, np, image, sequence) -> bool:
    hue, saturation, value = cv2.split(cv2.cvtColor(image, cv2.COLOR_BGR2HSV))
    price_hue = (hue <= 15) | (hue >= 165) | ((hue >= 45) & (hue <= 125))
    ink = price_hue & (saturation >= 65) & (value >= 50)
    radius = max(2, round(sequence.pitch * 0.22))
    narrow = 0
    for candle in sequence.candles:
        x = round(candle.x)
        for tip, body in (
            (candle.high, candle.body_top),
            (candle.low, candle.body_bottom),
        ):
            if abs(tip - body) < 4: continue  # fmt: skip # noqa: E701
            y = round(tip)
            row = ink[max(0, y - 1) : y + 2, max(0, x - radius) : x + radius + 1].any(
                axis=0
            )
            if len(row) != 2 * radius + 1: continue  # fmt: skip # noqa: E701
            if row[0] and row[-1]: return False  # fmt: skip # noqa: E701
            if not row[0] and not row[-1] and row[radius-1:radius+2].any(): narrow += 1  # fmt: skip # noqa: E701
    return narrow >= max(6, sequence.count * 0.5)


def _read_padded_chart(cv2, np, image) -> CandleSequence | None:
    # Remove only uniform columns. Chart coordinates still refer to the original image.
    height, width = image.shape[:2]
    if width <= height: return None  # fmt: skip # noqa: E701
    background = image[0, -1].astype(int)
    same = cv2.inRange(
        image, (background - 4).clip(0, 255), (background + 4).clip(0, 255)
    )
    active = np.flatnonzero(same.min(axis=0) == 0)
    if not len(active): return None  # fmt: skip # noqa: E701
    left, right = max(0, int(active[0]) - 12), min(width, int(active[-1]) + 13)
    if not 100 <= right - left <= 0.70 * width: return None  # fmt: skip # noqa: E701
    sequence = _read_panel(cv2, np, image[:, left:right])
    if sequence is None and (active[0] == 0 or active[-1] == width - 1):
        recovered = _read_inside_clipped_edge(cv2, np, image, background, left, right)
        if recovered is not None: sequence, left = recovered  # fmt: skip # noqa: E701
    if not sequence or sequence.count < 12 or not all(sequence.candles): return None  # fmt: skip # noqa: E701
    # Floating error bars also have rectangular bodies and wicks. Check whether
    # consecutive opens and closes follow the same moving price series.
    opens = np.array([c.open for c in sequence.candles])
    closes = np.array([c.close for c in sequence.candles])
    tolerance = max(2, 0.10 * np.median([c.low - c.high for c in sequence.candles]))
    if min(np.ptp(opens), np.ptp(closes)) < 4 * tolerance: return None  # fmt: skip # noqa: E701
    gaps = np.abs(opens[1:] - closes[:-1])
    if np.mean(gaps <= tolerance) < 0.75:
        # Small price gaps can recur in thinly traded markets. Require the
        # forward joins to follow one moving price series with visible wicks.
        reverse_gaps = np.abs(opens[:-1] - closes[1:])
        if gaps.max() > 2 * tolerance or gaps.mean() > 0.25 * np.abs(np.diff(opens)).mean(): return None  # fmt: skip # noqa: E701
        if np.mean(gaps < reverse_gaps) < 0.75: return None  # fmt: skip # noqa: E701
        if not _has_narrow_price_wicks(cv2, np, image[:, left:], sequence): return None  # fmt: skip # noqa: E701
    return replace(
        sequence,
        x_start=sequence.x_start + left,
        candles=tuple(replace(c, x=c.x + left) for c in sequence.candles),
    )


def _read_inside_clipped_edge(cv2, np, image, background, left, right):
    # JPEG ringing can cover the blank gutter between the last complete body
    # and a sliver at the physical edge. Fit only the intact price sequence.
    width = image.shape[1]
    background_mask = cv2.inRange(
        image, (background - 32).clip(0, 255), (background + 32).clip(0, 255)
    )
    active = np.flatnonzero(background_mask.min(axis=0) == 0)
    gutters = np.flatnonzero(np.diff(active) > 1)
    if not len(gutters): return None  # fmt: skip # noqa: E701
    if active[-1] == width - 1:
        right = int(active[gutters[-1] + 1])
        fragment_width = width - right
        right_edge = True
    elif active[0] == 0:
        left = int(active[gutters[0]]) + 1
        fragment_width = left
        right_edge = False
    else: return None  # fmt: skip # noqa: E701
    if fragment_width > 32 or right - left < 100: return None  # fmt: skip # noqa: E701
    sequence = _read_panel(cv2, np, image[:, left:right])
    if not sequence or not all(sequence.candles) or fragment_width >= 0.5 * sequence.pitch: return None  # fmt: skip # noqa: E701
    if right_edge: outside = left + sequence.candles[-1].x + sequence.pitch - (width - 1)  # fmt: skip # noqa: E701
    else: outside = sequence.pitch - (left + sequence.candles[0].x)  # fmt: skip # noqa: E701
    if 0 < outside <= 0.4 * sequence.pitch: return sequence, left  # fmt: skip # noqa: E701
    return None


def _read_panel(cv2, np, image) -> CandleSequence | None:
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    colored = cv2.inRange(hsv, (0, 75, 65), (179, 255, 255))
    monochrome = cv2.countNonZero(colored) < 0.001 * colored.size
    if not monochrome:
        sequence = _read_components(cv2, np, hsv, colored, monochrome=False)
        if sequence is not None:
            polarity = {c.bullish for c in sequence.candles}
            hues = hsv[:, :, 0][colored > 0]
            red_fraction = np.mean((hues <= 15) | (hues >= 165))
            green_fraction = np.mean((hues >= 45) & (hues <= 125))
            if len(polarity) == 2 or min(red_fraction,green_fraction) < 0.05: return sequence  # fmt: skip # noqa: E701
    # JPEG often retains a one-pixel wick in luminance but smears its hue into
    # adjacent columns. On a uniform canvas, recover edges from contrast.
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    samples = gray[::8, ::8].astype(np.int16)
    background = int(np.median(samples))
    if np.mean(abs(samples - background) <= 12) < 0.55: return None  # fmt: skip # noqa: E701
    mask = (
        cv2.inRange(gray, 0, background - 48)
        if background >= 128
        else cv2.inRange(gray, background + 48, 255)
    )
    sequence = _read_components(cv2, np, hsv, mask, monochrome=monochrome)
    if sequence is not None: return sequence  # fmt: skip # noqa: E701
    if monochrome: return _read_faint_hollow_bodies(cv2, np, hsv, gray)  # fmt: skip # noqa: E701
    return _read_touching_bodies(np, hsv, mask > 0)


def visible_monochrome_candle_lower_bound(cv2, np, image) -> int:
    """Count bodies independently measured in two overlapping prefixes."""
    height, width = image.shape[:2]
    if width < 280 or height < 120 or max(height, width) > 2400: return 0  # fmt: skip # noqa: E701
    sample = cv2.cvtColor(image[::4, ::4], cv2.COLOR_BGR2HSV)
    if np.mean(sample[:, :, 1] > 60) > 0.001: return 0  # fmt: skip # noqa: E701
    levels = sample[:, :, 2].astype(np.int16)
    background = int(np.median(levels))
    if np.mean(abs(levels - background) <= 12) < 0.60: return 0  # fmt: skip # noqa: E701

    prefixes = []
    for fraction in (0.55, 0.75):
        center = round(width * fraction)
        strip = image[:, center - 9 : center + 10].max(axis=2).astype(np.int16)
        edge = center - 9 + int(np.argmin((abs(strip - background) > 45).sum(axis=0)))
        sequence = detect_regular_candles(cv2, np, image[:, :edge])
        if not sequence or sequence.count < 24 or not all(sequence.candles): return 0  # fmt: skip # noqa: E701
        # Discard the last candle in each crop because the cut can clip its body.
        candles = sequence.candles[:-1]
        if candles[-1].x - candles[0].x < edge * 0.70: return 0  # fmt: skip # noqa: E701
        prefixes.append(candles)

    shorter, longer = prefixes
    if len(longer) < len(shorter) + 5: return 0  # fmt: skip # noqa: E701
    for first, second in zip(shorter, longer, strict=False):
        if abs(first.x - second.x) > 1: return 0  # fmt: skip # noqa: E701
        if max(abs(getattr(first, k) - getattr(second, k)) for k in ("open", "high", "low", "close")) > 2: return 0  # fmt: skip # noqa: E701
    return len(longer)


def _read_touching_bodies(np, hsv, ink):
    # At two to four pixels per candle, bodies can touch. The wick still
    # projects beyond both adjacent columns on a regular integer pixel grid.
    height, width = ink.shape
    counts = ink.sum(axis=0)
    extent = np.flatnonzero(counts >= 2)
    if len(extent) < 80 or extent[-1] - extent[0] < width * 0.5: return None  # fmt: skip # noqa: E701
    top = np.where(counts, ink.argmax(axis=0), height)
    bottom = np.where(counts, height - 1 - ink[::-1].argmax(axis=0), -1)
    upper = np.minimum(top[:-2], top[2:]) - top[1:-1]
    lower = bottom[1:-1] - np.maximum(bottom[:-2], bottom[2:])
    stems = np.zeros(width, dtype=bool)
    stems[1:-1] = (counts[1:-1] >= 4) & ((upper.clip(min=0) + lower.clip(min=0)) >= 2)
    centers = _dense_centers(np, stems, extent)
    if centers is None: return None  # fmt: skip # noqa: E701
    candles = []
    for x in centers:
        body = np.flatnonzero(ink[:, x - 1] & ink[:, x] & ink[:, x + 1])
        hues = hsv[body, x]
        saturated = hues[hues[:, 1] > 50, 0]
        hue = _median_hue(np, saturated) if saturated.size else -1
        if (
            not saturated.size
            or not (0 <= hue <= 20 or hue >= 160 or 40 <= hue <= 125)
            or np.any(np.diff(body) > 2)
            or counts[x] < 0.85 * (bottom[x] - top[x] + 1)
        ):
            candles.append(None)
            continue
        candles.append(
            PixelCandle(
                float(x),
                int(body[0]),
                int(body[-1]),
                int(top[x]),
                int(bottom[x]),
                bool(40 <= hue <= 125),
            )
        )
    if candles.count(None) > 0.08*len(candles) or len({c.bullish for c in candles if c}) < 2: return None  # fmt: skip # noqa: E701
    if any(all(c is None for c in candles[i:i+3]) for i in range(len(candles)-2)): return None  # fmt: skip # noqa: E701
    pitch = float(centers[-1] - centers[0]) / (len(centers) - 1)
    return _oriented_sequence(
        candles, pitch, float(centers[0]), blue=False, monochrome=False
    )


def _dense_centers(np, stems, extent):
    observed = int(stems.sum())
    if not 64 <= observed <= 512: return None  # fmt: skip # noqa: E701
    left, right = map(int, extent[[0, -1]])
    span = right - left
    # The first and last bodies can be only one pixel tall. Their outermost
    # column then falls below the two-pixel ink threshold used for extent.
    offsets = np.arange(-0.5, 2.51, 0.5)
    starts, ends = np.meshgrid(left + offsets, right - offsets)
    valid = (np.rint(starts) >= 1) & (np.rint(ends) < len(stems) - 1)
    if not valid.any(): return None  # fmt: skip # noqa: E701
    starts, ends = starts[valid], ends[valid]
    best_score, best = 0.82, None
    for count in range(
        max(64, int(span / 4), int(observed * 0.85)),
        min(512, int(span / 2) + 1, int(observed / 0.72)) + 1,
    ):
        grids = np.rint(np.linspace(starts, ends, count, axis=1)).astype(int)
        hits = stems[grids].sum(axis=1)
        index = int(hits.argmax())
        score = 2 * hits[index] / (observed + count)
        if score > best_score:
            best_score, best = score, (starts[index], ends[index], count)
    if best is None: return None  # fmt: skip # noqa: E701

    # Refine the two subpixel endpoints for this count only. Rounding an
    # endpoint by half a pixel can shift stems throughout a narrow chart.
    first, last, count = best
    offsets = np.arange(-0.5, 0.51, 0.125)
    starts, ends = np.meshgrid(first + offsets, last + offsets)
    valid = (np.rint(starts) >= 1) & (np.rint(ends) < len(stems) - 1)
    grids = np.rint(np.linspace(starts[valid], ends[valid], count, axis=1)).astype(int)
    return grids[np.argmax(stems[grids].sum(axis=1))]


def _median_hue(np, hues):
    # Red straddles both ends of the OpenCV hue circle.
    signed = hues.astype(np.int16)
    return float(np.median(np.where(signed >= 165, signed - 180, signed))) % 180


def _read_faint_hollow_bodies(cv2, np, hsv, gray):
    contrast = np.abs(gray.astype(np.int16) - int(np.median(gray))).astype(np.uint8)
    if np.mean(contrast <= 12) < 0.60: return None  # fmt: skip # noqa: E701
    threshold, _ = cv2.threshold(contrast, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    if threshold < 20: return None  # fmt: skip # noqa: E701
    levels = (max(48, round(threshold * 0.95)), max(55, round(threshold * 1.25)))
    sequence = _consistent_hollow_grid(cv2, np, hsv, contrast, levels)
    if sequence is not None or threshold < 35: return sequence  # fmt: skip # noqa: E701
    # Resizing a low-contrast JPEG can attenuate an entire one-pixel side wall.
    # Inspect the whole frame again so later candles remain part of the grid check.
    levels = (max(35, round(threshold * 0.70)), max(40, round(threshold * 0.78)))
    sequence = _consistent_hollow_grid(
        cv2, np, hsv, contrast, levels, verify_wicks=True
    )
    if sequence is not None and _weak_strokes_fit_centers(cv2, np, contrast, threshold, sequence): return sequence  # fmt: skip # noqa: E701
    return _consensus_hollow_grid(cv2, np, hsv, contrast, threshold)


def _near_complete_centers(np, bodies, width):
    if not 24 <= len(bodies) <= 512: return False  # fmt: skip # noqa: E701
    centers = np.sort([c.x for c, _ in bodies])
    gaps = np.diff(centers)
    pitch = float(np.median(gaps))
    if not 5 <= pitch <= width / 24 or np.ptp(centers) < 0.5 * width: return False  # fmt: skip # noqa: E701
    steps = np.rint(gaps / pitch)
    return (
        steps.min() >= 1
        and steps.max() <= 3
        and steps.sum() + 1 <= len(centers) / 0.9
        and np.max(abs(gaps / pitch - steps)) <= 0.24
    )


def _agree_on_candle(left, right):
    return (
        left.bullish == right.bullish
        and max(
            abs(left.body_top - right.body_top),
            abs(left.body_bottom - right.body_bottom),
            abs(left.high - right.high),
            abs(left.low - right.low),
        )
        <= 2
    )


def _hollow_readings(supported):
    # Compression can darken the empty center. Its outline and wicks must stay fixed
    # as progressively stronger contrast cuts expose the interior.
    hollow = [v for v in supported if v[2].bullish]
    filled = [v for v in supported if not v[2].bullish]
    hollow_levels = {v[1] for v in hollow}
    if len(hollow_levels)<3 or not filled: return []  # fmt: skip # noqa: E701
    if max(v[1] for v in filled)>=min(hollow_levels) or max(hollow_levels)-min(hollow_levels)<10: return []  # fmt: skip # noqa: E701
    reference = hollow[-1][2]
    if reference.body_bottom-reference.body_top<3: return []  # fmt: skip # noqa: E701
    for _, _, candle, _ in supported:
        displacement = max(
            abs(candle.body_top - reference.body_top),
            abs(candle.body_bottom - reference.body_bottom),
            abs(candle.high - reference.high),
            abs(candle.low - reference.low),
        )
        if displacement>1: return []  # fmt: skip # noqa: E701
    return hollow


def _matches_neighbor_prices(candles, slot):
    if slot==0 or slot==len(candles)-1: return False  # fmt: skip # noqa: E701
    left, candle, right = candles[slot - 1 : slot + 2]
    into = abs(left.close - candle.open)
    out = abs(candle.close - right.open)
    reversed_gap = abs(left.close - candle.close) + abs(candle.open - right.open)
    return max(into, out) <= 2 and reversed_gap >= into + out + 4


def _consensus_bodies(np, samples, check_neighbors):
    groups = []
    for cut, candle, width in sorted(samples, key=lambda item: item[1].x):
        if not groups or candle.x - groups[-1][0][1].x > 1.05: groups.append([])  # fmt: skip # noqa: E701
        groups[-1].append((cut, candle, width))

    supported_groups = []
    for group in groups:
        if len(group) > 14: return []  # fmt: skip # noqa: E701
        supported = []
        for cut, candle, width in group:
            levels = {
                level for level, other, _ in group if _agree_on_candle(candle, other)
            }
            if max(levels) - min(levels) >= 5: supported.append((len(levels), cut, candle, width))  # fmt: skip # noqa: E701
        if not supported: continue  # fmt: skip # noqa: E701
        if any(
            not _agree_on_candle(supported[0][2], candidate[2])
            for candidate in supported
        ):
            supported = _hollow_readings(supported)
            if not supported: return []  # fmt: skip # noqa: E701
            check_neighbors.append(len(supported_groups))
        supported_groups.append(supported)
    if not 24 <= len(supported_groups) <= 512: return []  # fmt: skip # noqa: E701
    typical_width = np.median(
        [np.median([v[3] for v in group]) for group in supported_groups]
    )

    def preference(v): return v[0], -abs(v[3] - typical_width), v[1]  # fmt: skip

    return [max(group, key=preference)[2:] for group in supported_groups]


def _consensus_hollow_grid(cv2, np, hsv, contrast, threshold):
    def read(level):
        mask = cv2.inRange(contrast, level, 255)
        bodies, _ = _component_bodies(
            cv2, np, hsv, mask, monochrome=True, allow_open_side=True
        )
        return bodies

    gate = max(24, round(0.58 * threshold))
    initial = read(gate)
    if not _near_complete_centers(np, initial, contrast.shape[1]): return None  # fmt: skip # noqa: E701
    # Compression can erase a different doji or side wall at each contrast.
    # Keep measured candles only. Every slot needs independent threshold support.
    samples = []
    for cut in sorted(
        {
            max(24, round(threshold * scale))
            for scale in (0.35, 0.43, 0.50, 0.58, 0.68, 0.79, 0.94)
        }
    ):
        bodies = initial if cut == gate else read(cut)
        if len(bodies) <= 512: samples.extend((cut, candle, width) for candle, width in bodies)  # fmt: skip # noqa: E701
    check_neighbors = []
    bodies = _consensus_bodies(np, samples, check_neighbors)
    if not bodies: return None  # fmt: skip # noqa: E701
    centers = np.asarray([c.x for c, _ in bodies])
    pitch = np.ptp(centers) / (len(centers) - 1)
    if not _fits_pixel_grid(np, centers, pitch): return None  # fmt: skip # noqa: E701
    sequence = _body_sequence(
        np, bodies, contrast.shape[1], monochrome=True, blue=False
    )
    if not sequence or not all(_matches_neighbor_prices(sequence.candles, i) for i in check_neighbors): return None  # fmt: skip # noqa: E701
    if _weak_strokes_fit_centers(cv2, np, contrast, threshold, sequence): return sequence  # fmt: skip # noqa: E701
    return None


def _weak_strokes_fit_centers(cv2, np, contrast, threshold, sequence):
    # Look below both body thresholds for a detached or interleaved faint candle.
    # Vertical opening removes single-row gridlines before checking the x positions.
    ink = cv2.inRange(contrast, max(14, round(threshold * 0.30)), 255)
    stems = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((4, 1), np.uint8))
    columns = np.flatnonzero(stems.any(axis=0))
    centers = np.array([c.x for c in sequence.candles])
    radius = sequence.pitch * 0.55
    if not len(columns) or columns[0] < centers[0] - radius or columns[-1] > centers[-1] + radius: return False  # fmt: skip # noqa: E701
    for group in np.split(columns, np.flatnonzero(np.diff(columns) > 1) + 1):
        middle = (int(group[0]) + int(group[-1])) / 2
        if np.min(abs(centers - middle)) > sequence.pitch * 0.37: return False  # fmt: skip # noqa: E701
    return True


def _consistent_hollow_grid(cv2, np, hsv, contrast, levels, *, verify_wicks=False):
    readings = []
    for level in levels:
        mask = cv2.inRange(contrast, level, 255)
        sequence = _read_components(
            cv2, np, hsv, mask, monochrome=True, allow_open_side=True
        )
        if sequence is None or sequence.count < 24: return None  # fmt: skip # noqa: E701
        readings.append(sequence)
    first, second = readings
    if first.count != second.count: return None  # fmt: skip # noqa: E701
    disagreements = 0
    for left, right in zip(first.candles, second.candles, strict=True):
        if abs(left.x - right.x) > 1: return None  # fmt: skip # noqa: E701
        difference = max(abs(left.open - right.open), abs(left.close - right.close))
        if verify_wicks: difference = max(difference, abs(left.high - right.high), abs(left.low - right.low))  # fmt: skip # noqa: E701
        if left.bullish != right.bullish or difference > 2: disagreements += 1  # fmt: skip # noqa: E701
    return first if disagreements <= 0.05 * first.count else None


def _has_open_side(np, pixels, edges):
    if pixels.shape[1] < 4: return False  # fmt: skip # noqa: E701
    caps = np.split(edges, np.flatnonzero(np.diff(edges) > 1) + 1)
    if len(caps) != 2 or any(len(cap) > 2 for cap in caps): return False  # fmt: skip # noqa: E701
    interior = pixels[caps[0][-1] + 1 : caps[1][0]]
    # A surviving vertical wall joins both horizontal caps around an empty body.
    return bool(
        (interior[:, 0].all() or interior[:, -1].all())
        and interior[:, 1:-1].mean() <= 0.22
        and (pixels[edges[0]] & pixels[edges[-1]]).mean() >= 0.80
    )


def _read_components(cv2, np, hsv, mask, *, monochrome, allow_open_side=False):
    bodies, blue = _component_bodies(
        cv2, np, hsv, mask, monochrome=monochrome, allow_open_side=allow_open_side
    )
    return _body_sequence(np, bodies, mask.shape[1], monochrome=monochrome, blue=blue)


def _component_bodies(cv2, np, hsv, mask, *, monochrome, allow_open_side):
    height, width = mask.shape
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if not 8 <= count - 1 <= 4096: return [], False  # fmt: skip # noqa: E701
    bodies = []
    blue = False
    for i in range(1, count):
        x, y, w, h, area = map(int, stats[i])
        if not 3 <= w <= width / 8 or h > height * 0.88 or area < 5: continue  # fmt: skip # noqa: E701
        pixels = labels[y : y + h, x : x + w] == i
        # Both outer edges of a hollow or filled body are present on these rows.
        row_width = w - pixels.argmax(axis=1) - pixels[:, ::-1].argmax(axis=1)
        edges = np.flatnonzero(pixels.any(axis=1) & (row_width >= max(3, w * 0.74)))
        if not len(edges): continue  # fmt: skip # noqa: E701
        if edges[-1] - edges[0] + 1 != len(edges) and not (allow_open_side and _has_open_side(np, pixels, edges)): continue  # fmt: skip # noqa: E701
        top, bottom = int(edges[0]), int(edges[-1])
        stem_columns = np.flatnonzero(
            pixels[:top].any(axis=0) | pixels[bottom + 1 :].any(axis=0)
        )
        if np.any(abs(stem_columns - (w-1)/2) > max(1.5, w*0.22)): continue  # fmt: skip # noqa: E701
        if monochrome:
            interior = pixels[top + 1 : bottom, 1:-1]
            bullish = bool(interior.size and interior.mean() < 0.5)
        else:
            hue = _median_hue(np, hsv[y : y + h, x : x + w, 0][pixels])
            if not (hue <= 15 or hue >= 165 or 45 <= hue <= 125): continue  # fmt: skip # noqa: E701
            blue |= 90 <= hue <= 125
            bullish = 45 <= hue <= 125
        bodies.append(
            (
                PixelCandle(
                    x + (w - 1) / 2, y + top, y + bottom, y, y + h - 1, bullish
                ),
                w,
            )
        )

    # Volume bars have a common baseline and no projecting wick.
    baselines = Counter(
        c.low for c, _ in bodies if c.body_top == c.high and c.body_bottom == c.low
    )
    bodies = [
        (c, w)
        for c, w in bodies
        if baselines[c.low] < max(5, len(bodies) * 0.23)
        or c.body_top != c.high
        or c.body_bottom != c.low
    ]
    return bodies, blue


def _body_sequence(np, bodies, width, *, monochrome, blue):
    if not 8 <= len(bodies) <= 512: return None  # fmt: skip # noqa: E701
    bodies.sort(key=lambda entry: entry[0].x)
    candles = [c for c, _ in bodies]
    widths = np.array([w for _, w in bodies])
    centers = np.array([c.x for c in candles])
    pitch = float((centers[-1] - centers[0]) / (len(centers) - 1))
    if pitch < 3 or np.ptp(centers) < width * 0.5: return None  # fmt: skip # noqa: E701
    if np.max(np.abs(np.diff(centers) - pitch)) > max(1.05, pitch * 0.12):
        if not monochrome or not _fits_pixel_grid(np, centers, pitch): return None  # fmt: skip # noqa: E701
    if max(widths) >= pitch or max(abs(widths - np.median(widths))) > max(1.5, np.median(widths)*0.23): return None  # fmt: skip # noqa: E701
    if sum(c.high < c.body_top or c.low > c.body_bottom for c in candles) < len(candles)*0.6: return None  # fmt: skip # noqa: E701
    return _oriented_sequence(
        candles, pitch, float(centers[0]), blue=blue, monochrome=monochrome
    )


def _fits_pixel_grid(np, centers, pitch):
    # Rasterization of hollow bodies can move adjacent centers in opposite
    # directions. Check every observed center against one grid, including the ends.
    if len(centers) < 24 or pitch < 5: return False  # fmt: skip # noqa: E701
    positions = np.arange(len(centers), dtype=float)
    slope, origin = np.polyfit(positions, centers, 1)
    residuals = centers - (origin + slope * positions)
    return (
        abs(slope - pitch) < 0.07
        and np.max(np.abs(residuals)) <= min(1.15, 0.16 * slope)
        and np.max(np.abs(np.diff(centers) - slope)) <= min(2.05, 0.28 * slope)
    )


def _oriented_sequence(candles, pitch, start, *, blue, monochrome):
    # Test both palette conventions against adjacent closes/opens. Ambiguous
    # grayscale bodies have no reliable polarity and stay on the fallback path.
    if monochrome and len({c.bullish for c in candles}) < 2: return None  # fmt: skip # noqa: E701
    normal, reverse = [], []
    for left, right in zip(candles, candles[1:], strict=False):
        if left is None or right is None: continue  # fmt: skip # noqa: E701
        left_open = left.body_bottom if left.bullish else left.body_top
        right_open = right.body_bottom if right.bullish else right.body_top
        normal.append(abs(left.close - right_open))
        reverse.append(abs(left_open - right.close))
    inverted = sum(reverse) + len(candles) < sum(normal) * 0.65
    ambiguous = sum(normal) + len(candles) >= sum(reverse) * 0.65
    if inverted or (blue and ambiguous):
        candles = [replace(c, bullish=not c.bullish) if c else None for c in candles]
    elif monochrome and ambiguous:
        return None
    return CandleSequence(
        tuple(candles),
        pitch,
        start,
    )
