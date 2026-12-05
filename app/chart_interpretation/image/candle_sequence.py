"""Read colored candles on an independently observed body-center lattice.

Body rectangles establish pitch before any resampling. Each wick must be a
same-color stem attached to that body's center; distant UI pixels are not wicks.
Unresolved palettes and irregular layouts retain the existing fallback paths.
"""

from collections import defaultdict
from dataclasses import dataclass, replace
from itertools import groupby

from app.candle_features.observed_slots import supported_observations
from app.chart_interpretation.image.candle_masks import (
    dominant_hue_peaks,
    hue_band_mask,
)


@dataclass(frozen=True)
class PixelCandle:
    x: float
    body_top: int
    body_bottom: int
    high: int
    low: int
    bullish: bool

    @property
    def open(self) -> int: return self.body_bottom if self.bullish else self.body_top  # fmt: skip

    @property
    def close(self) -> int:
        return self.body_top if self.bullish else self.body_bottom


@dataclass(frozen=True)
class CandleSequence:
    candles: tuple[PixelCandle | None, ...]
    pitch: float
    x_start: float
    recovered_from_gaps: bool = False

    @property
    def count(self) -> int:
        return len(self.candles)


def time_axis_candle_centers(
    cv2, np, panel, sequence: CandleSequence, x_offset: int
) -> tuple[float, float]:
    """Extend the fitted pitch only across adjacent, visibly colored candle bodies."""
    pitch = sequence.pitch
    first = x_offset + sequence.x_start
    observed = [i for i, candle in enumerate(sequence.candles) if candle is not None]
    hsv = cv2.cvtColor(panel, cv2.COLOR_BGR2HSV)
    width = panel.shape[1]
    colors = [
        hsv[(c.body_top + c.body_bottom) // 2, round(c.x) + x_offset]
        for c in sequence.candles
        if c is not None
    ]
    hues = [int(h) for h, s, v in colors if s > 75 and v > 65]
    if not hues: return first + observed[0] * pitch, first + observed[-1] * pitch  # fmt: skip # noqa: E701
    counts = np.bincount(hues, minlength=180)
    palette = np.flatnonzero(counts >= max(2, len(hues) * 0.08))
    half_body = max(1, round(pitch * 0.20))
    half_slot = max(2, round(pitch * 0.5))

    def has_body(x):
        center = round(x)
        left, right = max(0, center - half_slot), min(width, center + half_slot + 1)
        strip = hsv[:, left:right]
        mid = center - left
        for hue in palette:
            mask = (
                hue_band_mask(
                    cv2,
                    np,
                    strip,
                    int(hue),
                    radius=5,
                    saturation_floor=65,
                    value_floor=65,
                )
                > 0
            )
            rows = (
                mask[:, max(0, mid - half_body) : mid + half_body + 1].mean(axis=1)
                >= 0.8
            )
            # JPEG color bleed can leave a dim, same-hue separator between bodies.
            separator_value = strip[:, mid, 2] * 0.65
            if center >= half_slot: rows &= ~mask[:, 0] | (strip[:, 0, 2] < separator_value)  # fmt: skip # noqa: E701
            if center + half_slot < width: rows &= ~mask[:, -1] | (strip[:, -1, 2] < separator_value)  # fmt: skip # noqa: E701
            edges = np.flatnonzero(np.diff(np.r_[False, rows, False]))
            if np.any(edges[1::2] - edges[::2] >= max(2, pitch * 0.15)): return True  # fmt: skip # noqa: E701
            if half_body == 1 and 0 < mid < strip.shape[1] - 1:
                # At this scale a two-row doji can lose saturation at both
                # edges. Require its original strong center to continue as
                # a narrow wick immediately above or below the wider body.
                soft = (
                    hue_band_mask(
                        cv2,
                        np,
                        strip,
                        int(hue),
                        radius=5,
                        saturation_floor=45,
                        value_floor=65,
                    )
                    > 0
                )
                body = (
                    mask[:, mid]
                    & soft[:, mid - 1]
                    & soft[:, mid + 1]
                    & ~soft[:, 0]
                    & ~soft[:, -1]
                )
                wick = mask[:, mid] & ~mask[:, mid - 1] & ~mask[:, mid + 1]
                pairs = body[:-1] & body[1:]
                if np.any(pairs[2:] & wick[:-3] & wick[1:-2]) or np.any(pairs[:-2] & wick[2:-1] & wick[3:]): return True  # fmt: skip # noqa: E701
        return False

    def edge(observed_slot, direction):
        boundary = observed_slot
        slot = boundary + direction
        consecutive = 0
        while 0 <= round(first + slot * pitch) < width:
            if has_body(first + slot * pitch):
                consecutive += 1
                # Across an occluded slot, require another body on the same grid.
                if slot == boundary + direction or consecutive >= 2: boundary = slot  # fmt: skip # noqa: E701
            elif 0 <= slot < sequence.count:
                consecutive = 0
            else:
                break
            slot += direction
        return first + boundary * pitch

    return edge(observed[0], -1), edge(observed[-1], 1)


def detect_candle_sequence(cv2, np, crop, x_range) -> CandleSequence | None:
    if crop.size == 0: return None  # fmt: skip # noqa: E701
    rectangles = _body_rectangles(cv2, np, crop)
    if not 8 <= len(rectangles) <= 512:
        return None
    fit = _fit_lattice(np, rectangles, crop.shape[1])
    if fit is None:
        return None
    pitch, anchor = fit
    if x_range is None:
        centers = np.array(
            [(left + right - 1) / 2 for _, left, right, _, _ in rectangles]
        )
        offsets = (centers - anchor) / pitch
        aligned = centers[
            np.abs(offsets - np.rint(offsets)) * pitch <= max(0.8, pitch * 0.18)
        ]
        if len(aligned) < 8: return None  # fmt: skip # noqa: E701
        x_range = (aligned.min(), aligned.max())
    first = max(round((x_range[0] - anchor) / pitch), int(np.ceil(-anchor / pitch)))
    last = min(
        round((x_range[1] - anchor) / pitch),
        int(np.floor((crop.shape[1] - 1 - anchor) / pitch)),
    )
    if not 8 <= last - first + 1 <= 512:
        return None
    widths = {
        hue: float(
            np.median([right - left for h, left, right, _, _ in rectangles if h == hue])
        )
        for hue in sorted({r[0] for r in rectangles})
    }
    return _read_lattice(cv2, np, crop, widths, pitch, anchor, first, last)


def read_sparse_candles(cv2, np, crop, sequence):
    # The independently validated wide bodies already provide a row of centers
    # and their observed widths. Reuse that geometry for native OHLC sampling.
    widths = dict(sequence.body_widths)
    if any(not (45 <= hue <= 125 or hue >= 165 or hue <= 15) for hue in widths): return None  # fmt: skip # noqa: E701
    pitch = (sequence.centers[-1] - sequence.centers[0]) / (sequence.count - 1)
    return _read_lattice(
        cv2,
        np,
        crop,
        widths,
        pitch,
        sequence.centers[0],
        0,
        sequence.count - 1,
        sparse=True,
    )


def _read_lattice(cv2, np, crop, widths, pitch, anchor, first, last, *, sparse=False):
    slots, masks, edge_candidates = _slot_candidates(
        cv2, np, crop, widths, pitch, anchor, first, last, sparse=sparse
    )
    observed = [(i, candidates) for i, candidates in enumerate(slots) if candidates]
    if len(observed) < 8 or len(observed) / len(slots) < 0.55: return None  # fmt: skip # noqa: E701
    # A long unobserved region must not become a confident invented price path.
    longest_gap = max(
        right - left - 1
        for left, right in zip(
            [-1, *[i for i, _ in observed]],
            [*[i for i, _ in observed], len(slots)],
            strict=True,
        )
    )
    if longest_gap > max(3, len(slots) * 0.12): return None  # fmt: skip # noqa: E701
    selected = _continuous_path(np, observed, crop.shape[0])
    candles: list[PixelCandle | None] = [None] * len(slots)
    blue_palette = any(90 <= hue <= 125 for hue in widths)
    for i, candidate in selected:
        top, bottom, high, low, _close, hue, _area = candidate
        bullish = (45 <= hue < 90) or (blue_palette and (hue <= 15 or hue >= 165))
        if not sparse and widths[hue] >= 5:
            center = round(anchor + (first + i) * pitch)
            high, low = _flat_body_wicks(
                np, crop, masks[hue], center, top, bottom, high, low, widths[hue]
            )
        candles[i] = PixelCandle(
            float(anchor + (first + i) * pitch), top, bottom, high, low, bullish
        )
    recovered_edge = False
    for i, neighbor, candidate in edge_candidates:
        adjacent = candles[neighbor]
        if adjacent is None: continue  # fmt: skip # noqa: E701
        jump = (
            candidate.close - adjacent.open
            if i < neighbor
            else candidate.open - adjacent.close
        )
        if abs(jump) <= max(3, pitch * 0.35):
            candles[i] = candidate
            recovered_edge = True
    first_x = float(anchor + first * pitch)
    if not sparse: first_x = _complete_short_bodies(cv2, np, crop, candles, widths, pitch, first_x)  # fmt: skip # noqa: E701
    incomplete = any(c is None for c in candles)
    if incomplete and not sparse: first_x = _read_compressed_dojis(cv2, np, crop, candles, widths, pitch, first_x)  # fmt: skip # noqa: E701
    recovered = (incomplete or recovered_edge) and all(c is not None for c in candles)
    if _supports_reversed_palette(candles):
        candles = [replace(c, bullish=not c.bullish) if c else None for c in candles]
    return CandleSequence(
        tuple(candles), float(pitch), first_x, recovered_from_gaps=recovered
    )


def _supports_reversed_palette(candles) -> bool:
    """Require measured close/open continuity within each visible run."""
    bodies = [c for c in candles if c and c.body_bottom - c.body_top >= 3]
    if len(bodies) < 16 or len({c.bullish for c in bodies}) != 2: return False  # fmt: skip # noqa: E701
    evidence = 0
    for observed, group in groupby(candles, key=bool):
        if not observed: continue  # fmt: skip # noqa: E701
        run = list(group)
        if all(c.open == c.close for c in run): continue  # fmt: skip # noqa: E701
        supported = 0
        for left, right in zip(run, run[1:], strict=False):
            # Reversing the palette exchanges each candle's open and close.
            if abs(left.open - right.close) > 2: return False  # fmt: skip # noqa: E701
            if min(left.body_bottom - left.body_top, right.body_bottom - right.body_top) >= 3 and abs(left.close - right.open) >= 5: supported += 1  # fmt: skip # noqa: E701
        if supported < 2: return False  # fmt: skip # noqa: E701
        evidence += supported
    return 2 * evidence >= len(bodies)


def reversed_panel_extension(
    sequence, left: float, right: float
) -> CandleSequence | None:
    """Leave an isolated ambiguous price link outside the original crop unmeasured."""
    candles = list(sequence.candles)
    jumps = [
        i
        for i, (a, b) in enumerate(zip(candles, candles[1:], strict=False))
        if a and b and abs(a.open - b.close) > 2
    ]
    if len(jumps) != 1: return None  # fmt: skip # noqa: E701
    i = jumps[0]
    a, b = candles[i : i + 2]
    if not (b.x < left or a.x > right): return None  # fmt: skip # noqa: E701
    if min(abs(a.close - b.open), abs(a.open - b.close)) <= 5: return None  # fmt: skip # noqa: E701
    candles[i : i + 2] = [None, None]
    if not supported_observations(tuple(c is not None for c in candles)): return None  # fmt: skip # noqa: E701
    if not _supports_reversed_palette(candles): return None  # fmt: skip # noqa: E701
    oriented = tuple(replace(c, bullish=not c.bullish) if c else None for c in candles)
    return replace(sequence, candles=oriented)


def _read_compressed_dojis(cv2, np, crop, candles, widths, pitch, first_x):
    found = [i for i, candle in enumerate(candles) if candle is not None]
    if (
        pitch < 5 or len(found) == len(candles) or len(found) < max(16, 0.85 * len(candles))
        or found[0] > 3 or len(candles) - 1 - found[-1] > 3
    ): return first_x  # fmt: skip # noqa: E701
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.int16)
    radius = max(2, round(pitch * 0.50))

    def column(index):
        x = round(first_x + pitch * index)
        if x - radius < 0 or x + radius >= gray.shape[1]: return None  # fmt: skip # noqa: E701
        strip = gray[:, x - radius : x + radius + 1]
        delta = strip - (strip[:, :1] + strip[:, -1:]) / 2
        hue, saturation, value = hsv[:, x].astype(int).T
        palette = np.zeros(len(hue), bool)
        for center in widths:
            distance = abs(hue - center)
            palette |= np.minimum(distance, 180 - distance) <= 12
        ink = (
            palette & (saturation >= 45) & (value >= 55) & (abs(delta[:, radius]) >= 22)
        )
        return hue, delta, ink

    def is_background(index):
        sample = column(index)
        if sample is None: return False  # fmt: skip # noqa: E701
        _, delta, ink = sample
        return not ink.any() and np.count_nonzero(abs(delta[:, radius]) >= 22) <= 2

    left, right = 0, len(candles)
    while left < found[0] and is_background(left): left += 1  # fmt: skip # noqa: E701
    while right - 1 > found[-1] and is_background(right - 1): right -= 1  # fmt: skip # noqa: E701
    width = float(np.median(list(widths.values())))
    if width >= 4:
        for i in range(found[0] + 1, found[-1]):
            if candles[i] is not None or candles[i - 1] is None or candles[i + 1] is None: continue  # fmt: skip # noqa: E701
            sample = column(i)
            if sample is not None:
                candles[i] = _compressed_doji(
                    np,
                    first_x + i * pitch,
                    sample,
                    width,
                    widths,
                    pitch,
                    candles[i - 1],
                    candles[i + 1],
                )
    candles[:] = candles[left:right]
    return first_x + left * pitch


def _compressed_doji(np, x, sample, width, palette, pitch, before, after):
    hue, delta, ink = sample
    radius = delta.shape[1] // 2
    margin = max(before.low - before.high, after.low - after.high, 12)
    lo = max(1, min(before.high, after.high) - margin)
    hi = min(len(ink) - 1, max(before.low, after.low) + margin + 1)
    if hi <= lo: return None  # fmt: skip # noqa: E701
    sign = np.sign(delta[:, radius])
    strong = (
        sign[:, None] * delta >= np.maximum(18, abs(delta[:, radius]) * 0.43)[:, None]
    )
    breadth = strong.sum(axis=1)
    body = (
        ink
        & strong[:, radius - 1]
        & strong[:, radius + 1]
        & (breadth >= max(3, width * 0.55))
        & (breadth <= min(1.5 * width, pitch - 0.25))
    )
    body[:lo] = False
    body[hi:] = False
    edges = np.flatnonzero(np.diff(np.r_[False, body, False]))
    choice = None
    for top, end in zip(edges[::2], edges[1::2], strict=True):
        if not 1 <= end - top <= 3: continue  # fmt: skip # noqa: E701
        bottom = end - 1
        high, low = attached_stem_bounds(
            ink & (sign == sign[top]), int(top), int(bottom)
        )
        if top - high < 2 or low - bottom < 2: continue  # fmt: skip # noqa: E701
        stem = strong[:, radius - 1 : radius + 2]
        if stem[top - 2 : top].sum() > 4 or stem[end : end + 2].sum() > 4: continue  # fmt: skip # noqa: E701
        if choice is not None: return None  # fmt: skip # noqa: E701
        observed = int(np.median(hue[top:end]))
        closest = min(
            palette, key=lambda h: min(abs(h - observed), 180 - abs(h - observed))
        )
        bullish = 45 <= closest < 90 or (
            any(90 <= h <= 125 for h in palette) and (closest <= 15 or closest >= 165)
        )
        choice = PixelCandle(x, int(top), int(bottom), high, low, bullish)
    return choice


def _complete_short_bodies(cv2, np, crop, candles, widths, pitch, first_x):
    """Read short bodies only where both horizontal edges fit the measured grid."""
    missing = {i for i, candle in enumerate(candles) if candle is None}
    if pitch < 6 or len(missing) > min(3, len(candles) * 0.05): return first_x  # fmt: skip # noqa: E701
    colors = {hue: width for hue, width in widths.items() if width >= 4}
    if not colors: return first_x  # fmt: skip # noqa: E701
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    blue = any(90 <= h <= 125 for h in widths)
    for i in sorted(missing):
        if not 0 < i < len(candles) - 1 or i - 1 in missing or i + 1 in missing: continue  # fmt: skip # noqa: E701
        candles[i] = _short_body_at(
            cv2,
            np,
            hsv,
            first_x + i * pitch,
            pitch,
            colors,
            blue,
            candles[i - 1],
            candles[i + 1],
            require_wick=False,
        )
    # The strong-color extent can stop at the penultimate candle. An exterior
    # body has only one neighbor, so also require a narrow attached wick.
    for side in (1, -1):
        if len(candles) >= 512: break  # fmt: skip # noqa: E701
        neighbor = candles[-1] if side == 1 else candles[0]
        if neighbor is None: continue  # fmt: skip # noqa: E701
        x = first_x + (len(candles) if side == 1 else -1) * pitch
        candle = _short_body_at(
            cv2, np, hsv, x, pitch, colors, blue, neighbor, neighbor, require_wick=True
        )
        if candle is None: continue  # fmt: skip # noqa: E701
        if side == 1: candles.append(candle)  # fmt: skip # noqa: E701
        else:
            candles.insert(0, candle)
            first_x = x
    return first_x


def _short_body_at(
    cv2, np, hsv, x, pitch, widths, blue, before, after, *, require_wick
):
    center = round(x)
    half = int(np.ceil(pitch * 0.6)) + 1
    if center - half < 0 or center + half >= hsv.shape[1]: return None  # fmt: skip # noqa: E701
    margin = max(3, before.low - before.high, after.low - after.high)
    y0 = max(1, round(hsv.shape[0] * 0.07), min(before.high, after.high) - margin)
    y1 = min(hsv.shape[0] - 1, max(before.low, after.low) + margin + 1)
    if y0 >= y1: return None  # fmt: skip # noqa: E701
    found = None
    for hue, typical in widths.items():
        mask = (
            hue_band_mask(
                cv2,
                np,
                hsv[:, center - half : center + half + 1],
                hue,
                radius=4,
                saturation_floor=90,
                value_floor=70,
            )
            > 0
        )
        strip = mask[y0:y1]
        left = half - np.argmax(~strip[:, : half + 1][:, ::-1], axis=1) + 1
        right = half + np.argmax(~strip[:, half:], axis=1) - 1
        width = right - left + 1
        body = (
            strip[:, half]
            & (width >= typical * 0.80)
            & (width <= min(typical * 1.20, pitch - 0.5))
            & (abs(center + (left + right) / 2 - half - x) <= max(0.6, pitch * 0.08))
        )
        breaks = np.flatnonzero(np.diff(np.r_[False, body, False]))
        for lo, hi in zip(breaks[::2], breaks[1::2], strict=True):
            if not 2 <= hi - lo <= max(3, typical * 0.5) or lo == 0 or hi == len(body): continue  # fmt: skip # noqa: E701
            top, bottom = int(y0 + lo), int(y0 + hi - 1)
            high, low = attached_stem_bounds(mask[:, half], top, bottom)
            if require_wick:
                stem = np.r_[mask[high:top], mask[bottom + 1 : low + 1]]
                if (
                    len(stem) < 2
                    or np.count_nonzero(
                        stem[:, half] & (stem.sum(axis=1) <= typical * 0.5)
                    )
                    < 2
                ):
                    continue
            if found is not None: return None  # fmt: skip # noqa: E701
            bullish = 45 <= hue < 90 or (blue and (hue <= 15 or hue >= 165))
            found = PixelCandle(x, top, bottom, high, low, bullish)
    return found


def _body_rectangles(cv2, np, image):
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    foreground = cv2.inRange(hsv, np.array([0, 90, 70]), np.array([179, 255, 255]))
    rectangles = []
    for hue in dominant_hue_peaks(np, hsv, foreground, max_peaks=6):
        if not (45 <= hue <= 125 or hue >= 165 or hue <= 15):
            continue
        mask = hue_band_mask(
            cv2, np, hsv, hue, radius=4, saturation_floor=90, value_floor=70
        )
        runs = defaultdict(list)
        for y in range(int(image.shape[0] * 0.07), image.shape[0]):
            edges = np.diff(np.pad((mask[y] > 0).astype(np.int8), (1, 1)))
            for left, right in zip(
                np.flatnonzero(edges == 1), np.flatnonzero(edges == -1), strict=True
            ):
                if 2 <= right - left <= min(64, image.shape[1] * 0.04):
                    runs[int(left), int(right)].append(y)
        candidates = []
        for (left, right), rows in runs.items():
            for group in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1):
                if len(group) >= max(3, (right - left) * 0.5):
                    candidates.append((left, right, int(group[0]), int(group[-1])))
        if len(candidates) > 4096:
            return []
        candidates.sort(
            key=lambda rect: (rect[3] - rect[2] + 1) * (rect[1] - rect[0]),
            reverse=True,
        )
        chosen = []
        for left, right, top, bottom in candidates:
            center = (left + right - 1) / 2
            if not any(
                abs(center - (other_left + other_right - 1) / 2)
                <= max(1, (right - left) * 0.4)
                and min(bottom, other_bottom) >= max(top, other_top) - 3
                for other_left, other_right, other_top, other_bottom in chosen
            ):
                chosen.append((left, right, top, bottom))
            if len(chosen) > 512:
                return []
        widths = {right - left for left, right, _, _ in chosen}
        if not widths:
            continue
        typical = max(
            sorted(widths),
            key=lambda width: sum(
                (right - left) * min(bottom - top + 1, 4 * (right - left))
                for left, right, top, bottom in chosen
                if abs(right - left - width) <= 1
            ),
        )
        rectangles.extend(
            (hue, left, right, top, bottom)
            for left, right, top, bottom in chosen
            if typical * 0.55 <= right - left <= typical * 1.6
        )
    return rectangles


def _fit_lattice(np, rectangles, width):
    body_width = float(np.median([right - left for _, left, right, _, _ in rectangles]))
    groups = []
    for x in sorted({(left + right - 1) / 2 for _, left, right, _, _ in rectangles}):
        if groups and x - float(np.median(groups[-1])) < max(1, body_width * 0.45):
            groups[-1].append(x)
        else:
            groups.append([x])
    centers = np.array([np.median(group) for group in groups])
    if len(centers) < 8 or np.ptp(centers) < width * 0.3:
        return None
    best = None
    for pitch in np.arange(max(3, body_width * 1.05), min(65, body_width * 4), 0.02):
        for anchor in centers[:: max(1, len(centers) // 24)]:
            slots = np.round((centers - anchor) / pitch)
            near = np.abs(centers - anchor - slots * pitch) <= max(0.65, pitch * 0.15)
            ids = np.unique(slots[near])
            if len(ids) < 8:
                continue
            coverage = len(ids) / (int(np.ptp(ids)) + 1)
            if coverage < 0.55:
                continue
            score = len(ids) * coverage
            if best is None or score > best[0]:
                best = score, pitch, anchor, near
    if best is None:
        return None
    _, pitch, anchor, near = best
    for _ in range(4):
        slots = np.round((centers - anchor) / pitch)
        pitch, anchor = np.polyfit(slots[near], centers[near], 1)
        near = np.abs(centers - anchor - slots * pitch) <= max(0.8, pitch * 0.18)
    if np.ptp(centers[near]) < width * 0.3:
        return None
    return float(pitch), float(anchor)


def _slot_candidates(cv2, np, image, widths, pitch, anchor, first, last, *, sparse):
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    hues = sorted(widths)
    masks = {
        hue: hue_band_mask(
            cv2,
            np,
            hsv,
            hue,
            radius=12 if sparse else 5,
            saturation_floor=45 if sparse else 55,
            value_floor=45,
        )
        for hue in hues
    }
    body_masks = {
        hue: hue_band_mask(
            cv2,
            np,
            hsv,
            hue,
            radius=10 if sparse else 4,
            saturation_floor=65 if sparse else 90,
            value_floor=70,
        )
        for hue in hues
    }
    gap_ratio = 0.90 if sparse else 0.65
    minimum_body = 0.18 if sparse else 0.5
    blue_palette = any(90 <= hue <= 125 for hue in hues)

    def read_slot(index, *, upper_edge=False):
        center = anchor + index * pitch
        candidates = []
        for hue, mask in masks.items():
            body_width = min(widths[hue], pitch * 0.85)
            left = max(0, int(round(center - body_width * 0.45)))
            right = min(mask.shape[1], int(round(center + body_width * 0.45)) + 1)
            if right <= left:
                continue
            row_counts = np.sum(mask[:, left:right] > 0, axis=1)
            core_counts = np.sum(body_masks[hue][:, left:right] > 0, axis=1)
            if np.count_nonzero(core_counts >= max(1, (right - left) * 0.60)) >= 3:
                row_counts = core_counts
            rows = np.flatnonzero(row_counts >= max(1, (right - left) * 0.60))
            for group in np.split(
                rows, np.flatnonzero(np.diff(rows) > max(2, body_width * gap_ratio)) + 1
            ):
                if not len(group):
                    continue
                top, bottom = int(group[0]), int(group[-1])
                if (top < image.shape[0] * 0.07) != upper_edge:
                    continue
                column = min(mask.shape[1] - 1, max(0, round(center)))
                if _wide_overlay(np, mask, column, top, bottom, pitch):
                    continue
                high, low = attached_stem_bounds(mask[:, column] > 0, top, bottom)
                extension = top - high + low - bottom
                minimum_wick = (
                    max(2, body_width * 0.10) if sparse else max(3, body_width * 0.25)
                )
                if (
                    bottom - top + 1 < max(1, body_width * minimum_body)
                    and extension < minimum_wick
                ):
                    continue
                if low - high < max(1, body_width * 0.4):
                    continue
                if upper_edge and not _header_body(
                    np, body_masks[hue], mask, column, body_width, pitch, top, bottom, high, low
                ): continue  # fmt: skip # noqa: E701
                bullish = (45 <= hue < 90) or (
                    blue_palette and (hue <= 15 or hue >= 165)
                )
                candidates.append(
                    (
                        top,
                        bottom,
                        high,
                        low,
                        top if bullish else bottom,
                        hue,
                        int(row_counts[group].sum()),
                    )
                )
        # Bound path selection even on pathological images full of colored text.
        return sorted(candidates, key=lambda c: c[6], reverse=True)[:12]

    slots = [read_slot(index) for index in range(first, last + 1)]
    if not sparse: _exclude_clipped_histogram(slots, image.shape[0])  # fmt: skip # noqa: E701
    occupied = [i for i, candidates in enumerate(slots) if candidates]
    edges = []
    if occupied and not sparse:
        # Only adjacent slots can continue the price path into the header.
        for origin, step in ((occupied[0], -1), (occupied[-1], 1)):
            for distance in (1, 2, 3):
                i = origin + step * distance
                if not 0 <= i < len(slots): break  # fmt: skip # noqa: E701
                upper = read_slot(first + i, upper_edge=True)
                if len(upper) != 1: break  # fmt: skip # noqa: E701
                top, bottom, high, low, _close, hue, _area = upper[0]
                bullish = (45 <= hue < 90) or (
                    blue_palette and (hue <= 15 or hue >= 165)
                )
                edges.append(
                    (
                        i,
                        i - step,
                        PixelCandle(
                            anchor + (first + i) * pitch,
                            top,
                            bottom,
                            high,
                            low,
                            bullish,
                        ),
                    )
                )
    return slots, masks, edges


def _exclude_clipped_histogram(slots, height):
    """A cut through a separate volume panel can leave only its bar tops."""

    def clipped(candidate):
        top, bottom, high, low = candidate[:4]
        return (
            high == top
            and low == bottom == height - 1
            and top > height * 0.64
            and bottom - top >= 2
        )

    lower = {}
    for i, candidates in enumerate(slots):
        tops = [c[0] for c in candidates if clipped(c)]
        if tops: lower[i] = min(tops)  # fmt: skip # noqa: E701
    if len(lower) < max(8, len(slots) * 0.12): return  # fmt: skip # noqa: E701
    if max(lower) - min(lower) < len(slots) * 0.35 or max(lower.values()) - min(lower.values()) < 4: return  # fmt: skip # noqa: E701
    # Repeated flat bottoms also occur when the price chart itself is cropped.
    # Require a separate track of wick-bearing price bodies above these bars.
    price_slots = sum(
        any(
            c[3] < top - height * 0.06 and (c[2] < c[0] or c[3] > c[1])
            for c in slots[i]
        )
        for i, top in lower.items()
    )
    if price_slots < max(5, len(lower) * 0.35): return  # fmt: skip # noqa: E701
    for i in lower: slots[i] = [c for c in slots[i] if not clipped(c)]  # fmt: skip # noqa: E701


def _header_body(np, mask, wick_mask, x, width, pitch, top, bottom, high, low):
    # The header can contain colored text. Require a centered rectangle and
    # narrow stems on both ends before checking the adjacent price transition.
    half = max(3, round(pitch * 0.5))
    if (
        width < 4 or x < half or x + half >= mask.shape[1] or top - high < 2
        or low - bottom < 2 or bottom - top < 2
    ): return False  # fmt: skip # noqa: E701
    strip = mask[:, x - half : x + half + 1] > 0
    rows = strip[np.linspace(top, bottom, min(7, bottom - top + 1)).astype(int)]
    left, right = rows.argmax(axis=1), 2 * half - rows[:, ::-1].argmax(axis=1)
    spans = right - left + 1
    if not np.all(
        rows[:, half] & (spans == rows.sum(axis=1)) & (spans >= 0.75 * width)
        & (spans <= 1.3 * width) & (abs((left + right) / 2 - half) <= 1)
    ): return False  # fmt: skip # noqa: E701
    stems = (
        wick_mask[[top - 2, top - 1, bottom + 1, bottom + 2], x - half : x + half + 1]
        > 0
    )
    core = strip[[top - 2, top - 1, bottom + 1, bottom + 2]]
    narrow = (stems[:, half] & (stems.sum(axis=1) <= max(2, width * 0.55))) | (
        core[:, half] & (core.sum(axis=1) <= max(2, width * 0.45))
    )
    return bool(narrow[:2].any() and narrow[2:].any() and narrow.sum() >= 3)


def _flat_body_wicks(np, image, mask, center, top, bottom, high, low, body_width):
    """Separate an opaque price wick from a lighter, same-hue volume bar."""
    radius = max(2, round(body_width * 0.35))
    if center - radius < 0 or center + radius >= image.shape[1]: return high, low  # fmt: skip # noqa: E701
    middle_row = image[(top + bottom) // 2, center - radius : center + radius + 1]
    paint = middle_row[radius].astype("int16")
    if np.max(abs(middle_row.astype("int16") - paint)) > 2: return high, low  # fmt: skip # noqa: E701
    # Body rows must corroborate the center color before resolving a wick
    # one pixel to either side of the fitted center.
    body = image[
        top : bottom + 1 : max(1, (bottom - top) // 4), center - 1 : center + 2
    ]
    if (np.max(abs(body.astype("int16") - paint), axis=2) <= 2).mean() < 0.90: return high, low  # fmt: skip # noqa: E701
    columns = image[:, center - 1 : center + 2].astype("int16")
    ink = (np.max(abs(columns - paint), axis=2) <= 3).any(axis=1)
    solid_high, solid_low = attached_stem_bounds(ink, top, bottom)

    def endpoint(known, solid, step):
        if (solid - known) * step >= 0: return solid  # fmt: skip # noqa: E701
        # Retain a narrow, lighter stem. Stop where it widens to a block.
        for y in range(solid + step, known + step, step):
            if (
                mask[y, center]
                and (mask[y, center - radius : center + radius + 1] > 0).mean() >= 0.80
            ):
                return y - step
        return known

    return endpoint(high, solid_high, -1), endpoint(low, solid_low, 1)


def _wide_overlay(np, mask, column, top, bottom, pitch):
    spans = []
    for y in np.linspace(top, bottom, min(7, bottom - top + 1)).astype(int):
        row = mask[y]
        left = right = column
        while left > 0 and row[left - 1] and column - left <= pitch * 4:
            left -= 1
        while right < len(row) - 1 and row[right + 1] and right - column <= pitch * 4:
            right += 1
        spans.append(right - left + 1)
    return np.percentile(spans, 75) > pitch * 3


def attached_stem_bounds(stem, top: int, bottom: int) -> tuple[int, int]:
    high, low = top, bottom
    for step, start in ((-1, top - 1), (1, bottom + 1)):
        misses = 0
        end = top if step < 0 else bottom
        for y in range(start, -1 if step < 0 else len(stem), step):
            if stem[y]:
                end, misses = y, 0
            else:
                misses += 1
            if misses > 1:
                break
        if step < 0:
            high = end
        else:
            low = end
    return high, low


def _continuous_path(np, observed, height):
    costs, backs = [], []
    for position, (_index, candidates) in enumerate(observed):
        emission = np.array([-0.02 * np.log1p(c[6]) for c in candidates])
        back = []
        if position:
            previous = observed[position - 1][1]
            for index, candidate in enumerate(candidates):
                transitions = [
                    costs[-1][i]
                    + (
                        max(0, p[2] - candidate[3], candidate[2] - p[3])
                        + abs(candidate[4] - p[4]) * 0.1
                    )
                    / height
                    * 8
                    for i, p in enumerate(previous)
                ]
                chosen = int(np.argmin(transitions))
                emission[index] += transitions[chosen]
                back.append(chosen)
        costs.append(emission)
        backs.append(back)
    index = int(np.argmin(costs[-1]))
    selected = []
    for position in range(len(observed) - 1, -1, -1):
        slot, candidates = observed[position]
        selected.append((slot, candidates[index]))
        if position:
            index = backs[position][index]
    return list(reversed(selected))
