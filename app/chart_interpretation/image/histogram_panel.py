"""Identify a separate volume histogram below a landscape price chart."""

from dataclasses import dataclass, replace

from app.chart_interpretation.image.candle_sequence import (
    CandleSequence,
    detect_candle_sequence,
    time_axis_candle_centers,
)


@dataclass(frozen=True)
class HistogramPricePanel:
    edge: int
    prices: CandleSequence
    adjacent_volume_centers: frozenset[int]


def detect_histogram_price_panel(
    cv2, np, image, full_frame_sequence: CandleSequence | None = None
) -> HistogramPricePanel | None:
    height, width = image.shape[:2]
    if height < 100 or height > 1.25 * width or width > 2400: return None  # fmt: skip # noqa: E701
    lower_start = int(height * 0.58)
    hue, saturation, value = cv2.split(
        cv2.cvtColor(image[lower_start:], cv2.COLOR_BGR2HSV)
    )
    palette = (hue < 16) | (hue > 165) | ((hue >= 45) & (hue <= 125))
    ink = palette & (saturation >= 100) & (value >= 81)
    occupancy = ink.sum(axis=1)
    lower_band = int(height * 0.79) - lower_start
    # Many filled bars lose color on the same row, even after JPEG compression.
    drop = occupancy[lower_band:-3] - occupancy[lower_band + 3 :]
    if drop.max() < width * 0.13: return None  # fmt: skip # noqa: E701
    baseline = lower_band + int(np.argmax(drop))
    quiet = np.flatnonzero(occupancy[:baseline] <= max(2, width * 0.003))
    gaps = [
        rows
        for rows in np.split(quiet, np.flatnonzero(np.diff(quiet) > 1) + 1)
        if len(rows) >= max(6, height * 0.012) and baseline - rows[-1] >= height * 0.035
    ]
    if not gaps: return None  # fmt: skip # noqa: E701
    last_quiet = int(gaps[-1][-1])
    edge = lower_start + last_quiet - 1
    # The regular reader already measured these full-frame positions.
    if full_frame_sequence and all(c.body_top < edge for c in full_frame_sequence.candles if c): return None  # fmt: skip # noqa: E701
    panel = image[:edge]
    sequence = detect_candle_sequence(cv2, np, panel, None)
    if sequence is None or sequence.pitch < 3: return None  # fmt: skip # noqa: E701
    observed = [c for c in sequence.candles if c is not None]
    if len(observed) < max(18, sequence.count * 0.80) or observed[-1].x - observed[0].x < width * 0.45: return None  # fmt: skip # noqa: E701
    wick_count = sum(
        c.body_top - c.high >= 3 or c.low - c.body_bottom >= 3 for c in observed
    )
    if wick_count < max(7, len(observed) * 0.15): return None  # fmt: skip # noqa: E701
    if max(c.low for c in observed) - min(c.high for c in observed) < height * 0.15: return None  # fmt: skip # noqa: E701

    # A matching bar below many of the price candles must have its own height
    # and visible space at its sides. This excludes horizontal price guides.
    margin = max(1, round(sequence.pitch * 0.47))

    def bar_height(x: int) -> int:
        if x - margin < 0 or x + margin >= width: return 0  # fmt: skip # noqa: E701
        column = ink[last_quiet + 1 : baseline + 4, x]
        active = np.flatnonzero(column)
        if not len(active): return 0  # fmt: skip # noqa: E701
        end = int(active[-1])
        if abs(baseline - (last_quiet + 1 + end)) > 3: return 0  # fmt: skip # noqa: E701
        start = end
        while start and column[start - 1]: start -= 1  # fmt: skip # noqa: E701
        if end - start < 2: return 0  # fmt: skip # noqa: E701
        middle = last_quiet + 1 + (start + end) // 2
        if ink[middle, x - margin] and ink[middle, x + margin]: return 0  # fmt: skip # noqa: E701
        return end - start + 1

    heights, centers = [], []
    for candle in observed:
        height_at_center = bar_height(round(candle.x))
        if not height_at_center: continue  # fmt: skip # noqa: E701
        heights.append(height_at_center)
        centers.append(candle.x)
    if len(heights) < max(12, len(observed) * 0.45) or np.ptp(centers) < width * 0.45 or np.ptp(heights) < height * 0.03: return None  # fmt: skip # noqa: E701
    # The color-based price reader can already extend up to three slots. Keep
    # the next lower-panel observation on either side for an independent check.
    ends = (*range(-4, 0), *range(sequence.count, sequence.count + 4))
    adjacent = (round(sequence.x_start + i * sequence.pitch) for i in ends)
    return HistogramPricePanel(
        edge, sequence, frozenset(x for x in adjacent if bar_height(x) >= 4)
    )


def extend_price_panel_sequence(
    cv2, np, panel, sequence: CandleSequence
) -> CandleSequence:
    left, right = time_axis_candle_centers(cv2, np, panel, sequence, 0)
    end = sequence.x_start + (sequence.count - 1) * sequence.pitch
    before = round((sequence.x_start - left) / sequence.pitch)
    after = round((right - end) / sequence.pitch)
    if not (0 <= before <= 3 and 0 <= after <= 3 and before + after): return sequence  # fmt: skip # noqa: E701
    extended = detect_candle_sequence(cv2, np, panel, (left, right))
    if extended is None or extended.count != sequence.count + before + after: return sequence  # fmt: skip # noqa: E701
    if (before and not all(extended.candles[:before])) or (after and not all(extended.candles[-after:])): return sequence  # fmt: skip # noqa: E701
    return extended


def recover_volume_aligned_ends(cv2, np, panel, sequence, volume_centers):
    left = sequence.x_start
    pitch = sequence.pitch
    right = left + (sequence.count - 1) * pitch
    before = int(round(left - pitch) in volume_centers)
    after = int(round(right + pitch) in volume_centers)
    if not (before or after): return sequence  # fmt: skip # noqa: E701
    probe = detect_candle_sequence(
        cv2, np, panel, (left - before * pitch, right + after * pitch)
    )
    if probe is None or probe.count != sequence.count + before + after: return sequence  # fmt: skip # noqa: E701

    def supported(candle, neighbor, earlier):
        if not candle or not neighbor or candle.body_top == candle.body_bottom: return False  # fmt: skip # noqa: E701
        if candle.body_top - candle.high < 2 or candle.low - candle.body_bottom < 2: return False  # fmt: skip # noqa: E701
        # A plus glyph or trade mark on the same grid is not a price body.
        jump = (
            abs(candle.close - neighbor.open)
            if earlier
            else abs(candle.open - neighbor.close)
        )
        return jump <= max(
            4, (candle.low - candle.high + neighbor.low - neighbor.high) * 0.25
        )

    first = (
        probe.candles[:1]
        if before and supported(probe.candles[0], sequence.candles[0], True)
        else ()
    )
    last = (
        probe.candles[-1:]
        if after and supported(probe.candles[-1], sequence.candles[-1], False)
        else ()
    )
    if not (first or last): return sequence  # fmt: skip # noqa: E701
    return replace(
        sequence,
        x_start=first[0].x if first else left,
        candles=first + sequence.candles + last,
    )


def confirms_wider_price_track(np, price, current, x_offset, y_offset, edge):
    if abs(current.pitch - price.pitch) > 0.035 * price.pitch: return False  # fmt: skip # noqa: E701
    if price.count - current.count < max(4, price.count * 0.07): return False  # fmt: skip # noqa: E701
    anchor = current.x_start + x_offset
    differences = []
    outside = []
    for candle in price.candles:
        if candle is None: continue  # fmt: skip # noqa: E701
        slot = round((candle.x - anchor) / current.pitch)
        if not 0 <= slot < current.count:
            outside.append(candle)
            continue
        match = current.candles[slot]
        if match is None or abs(candle.x - match.x - x_offset) > 0.28 * price.pitch: continue  # fmt: skip # noqa: E701
        differences.append(
            max(
                abs(candle.close - match.close - y_offset),
                abs(candle.open - match.open - y_offset),
            )
        )
    observed = sum(c is not None for c in current.candles)
    if len(differences) < max(12, 0.8 * observed): return False  # fmt: skip # noqa: E701
    if np.median(differences) > 3 or np.quantile(differences, 0.85) > max(6, edge * 0.024): return False  # fmt: skip # noqa: E701
    wick_count = sum(
        c.body_top - c.high >= 2 or c.low - c.body_bottom >= 2 for c in outside
    )
    return wick_count >= max(3, len(outside) * 0.45)
