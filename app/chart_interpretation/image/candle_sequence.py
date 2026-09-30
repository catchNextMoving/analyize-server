"""Read colored candles on an independently observed body-center lattice.

Body rectangles establish pitch before any resampling. Each wick must be a
same-color stem attached to that body's center; distant UI pixels are not wicks.
Unresolved palettes and irregular layouts retain the existing fallback paths.
"""

from collections import defaultdict
from dataclasses import dataclass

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
    def close(self) -> int:
        return self.body_top if self.bullish else self.body_bottom


@dataclass(frozen=True)
class CandleSequence:
    candles: tuple[PixelCandle | None, ...]
    pitch: float
    x_start: float

    @property
    def count(self) -> int:
        return len(self.candles)


def detect_candle_sequence(cv2, np, crop, x_range) -> CandleSequence | None:
    if crop.size == 0 or x_range is None:
        return None
    rectangles = _body_rectangles(cv2, np, crop)
    if not 8 <= len(rectangles) <= 512:
        return None
    fit = _fit_lattice(np, rectangles, crop.shape[1])
    if fit is None:
        return None
    pitch, anchor = fit
    first = max(round((x_range[0] - anchor) / pitch), int(np.ceil(-anchor / pitch)))
    last = min(
        round((x_range[1] - anchor) / pitch),
        int(np.floor((crop.shape[1] - 1 - anchor) / pitch)),
    )
    if not 8 <= last - first + 1 <= 512:
        return None
    slots = _slot_candidates(cv2, np, crop, rectangles, pitch, anchor, first, last)
    observed = [(i, candidates) for i, candidates in enumerate(slots) if candidates]
    if len(observed) < 8 or len(observed) / len(slots) < 0.55:
        return None
    # A long unobserved region must not become a confident invented price path.
    longest_gap = max(
        right - left - 1
        for left, right in zip(
            [-1, *[i for i, _ in observed]],
            [*[i for i, _ in observed], len(slots)],
            strict=True,
        )
    )
    if longest_gap > max(3, len(slots) * 0.12):
        return None
    selected = _continuous_path(np, observed, crop.shape[0])
    candles: list[PixelCandle | None] = [None] * len(slots)
    blue_palette = any(90 <= hue <= 125 for hue, *_ in rectangles)
    for i, candidate in selected:
        top, bottom, high, low, _close, hue, _area = candidate
        bullish = (45 <= hue < 90) or (blue_palette and (hue <= 15 or hue >= 165))
        candles[i] = PixelCandle(
            float(anchor + (first + i) * pitch), top, bottom, high, low, bullish
        )
    return CandleSequence(tuple(candles), float(pitch), float(anchor + first * pitch))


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


def _slot_candidates(cv2, np, image, rectangles, pitch, anchor, first, last):
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    hues = sorted({right[0] for right in rectangles})
    masks = {
        hue: hue_band_mask(
            cv2, np, hsv, hue, radius=5, saturation_floor=55, value_floor=45
        )
        for hue in hues
    }
    body_masks = {
        hue: hue_band_mask(
            cv2, np, hsv, hue, radius=4, saturation_floor=90, value_floor=70
        )
        for hue in hues
    }
    widths = {
        hue: float(
            np.median([right - left for h, left, right, _, _ in rectangles if h == hue])
        )
        for hue in hues
    }
    blue_palette = any(90 <= hue <= 125 for hue in hues)
    slots = []
    for index in range(first, last + 1):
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
                rows, np.flatnonzero(np.diff(rows) > max(2, body_width * 0.65)) + 1
            ):
                if not len(group):
                    continue
                top, bottom = int(group[0]), int(group[-1])
                if top < image.shape[0] * 0.07:
                    continue
                column = min(mask.shape[1] - 1, max(0, round(center)))
                if _wide_overlay(np, mask, column, top, bottom, pitch):
                    continue
                high, low = attached_stem_bounds(mask[:, column] > 0, top, bottom)
                extension = top - high + low - bottom
                if bottom - top + 1 < max(1, body_width * 0.5) and extension < max(
                    3, body_width * 0.25
                ):
                    continue
                if low - high < max(1, body_width * 0.4):
                    continue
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
        slots.append(sorted(candidates, key=lambda c: c[6], reverse=True)[:12])
    return slots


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
