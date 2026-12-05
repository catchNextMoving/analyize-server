"""Check whether a landscape content crop cut through a continuous price chart."""

from dataclasses import replace

from app.candle_features.observed_slots import supported_observations
from app.chart_interpretation.image.histogram_panel import confirms_wider_price_track


def has_partial_landscape_crop(detection, shape):
    height, width = shape[:2]
    if detection.method != "colored_content" or width > 2400 or height < 100 or height > 1.3 * width: return False  # fmt: skip # noqa: E701
    region = detection.region
    return (
        region.x_start >= 0.045 * width
        or region.x_end <= 0.94 * width
        or region.y_start >= 0.08 * height
        or region.y_end <= 0.92 * height
    )


def _crosses_panel_divider(np, image, track):
    height, width = image.shape[:2]
    left = max(4, round(track.x_start))
    right = min(width - 4, round(track.x_start + (track.count - 1) * track.pitch) + 1)
    if left >= right: return False  # fmt: skip # noqa: E701
    strip = image[
        int(0.08 * height) : int(0.78 * height) : 2, left - 4 : right + 4
    ].astype("int16")
    middle = strip[:, 4:-4]
    before, after = middle - strip[:, :-8], middle - strip[:, 8:]
    contrasting = ((before >= 34) & (after >= 34)) | ((before <= -34) & (after <= -34))
    if np.any(contrasting.any(axis=2).mean(axis=0) >= 0.76): return True  # fmt: skip # noqa: E701
    # A broad, faint pane border survives compression across adjacent columns.
    faint = ((before >= 10) & (after >= 10)) | ((before <= -10) & (after <= -10))
    sustained = faint.any(axis=2).mean(axis=0) >= 0.70
    return bool(np.any(sustained[:-2] & sustained[1:-1] & sustained[2:]))


def _discontinuous(a, b): return abs(a.close - b.open) > max(6, 0.5 * (a.low - a.high + b.low - b.high))  # fmt: skip


def full_frame_price_track(np, image, region, current, read_full_frame):
    if not current or current.count < 16: return None  # fmt: skip # noqa: E701
    wider = read_full_frame()
    if not wider or not confirms_wider_price_track(np, wider, current, region.x_start, region.y_start, image.shape[0]): return None  # fmt: skip # noqa: E701
    start = current.x_start + region.x_start
    left = start - 0.5 * current.pitch
    right = start + (current.count - 0.5) * current.pitch
    extra = [c for c in wider.candles if c and (c.x < left or c.x > right)]
    clipped = sum(
        not region.x_start <= c.x < region.x_end
        or c.body_bottom < region.y_start
        or c.body_top >= region.y_end
        for c in extra
    )
    if clipped < max(2, 0.25 * len(extra)) or _crosses_panel_divider(np, image, wider): return None  # fmt: skip # noqa: E701
    adjacent = [
        (a, b)
        for a, b in zip(wider.candles, wider.candles[1:], strict=False)
        if a and b
    ]
    # The original crop may already include a few candles of a neighboring
    # pane. Check for separated price ranges across the entire proposed chart.
    for a, b in adjacent:
        gap = max(a.high, b.high) - min(a.low, b.low)
        tolerance = max(
            4, image.shape[0] * 0.02, 0.5 * min(a.low - a.high, b.low - b.high)
        )
        if gap > tolerance and _discontinuous(a, b): return None  # fmt: skip # noqa: E701
    pairs = [(a, b) for a, b in adjacent if a.x < left or b.x > right]
    if len(pairs) < 3: return None  # fmt: skip # noqa: E701
    jumps = [(a, b) for a, b in pairs if _discontinuous(a, b)]
    if jumps:
        if len(jumps) != 1 or len(pairs) < 10: return None  # fmt: skip # noqa: E701
        # Only the newly proposed candle at the join can be discarded.
        # Keep its time slot between the confirmed observations on either side.
        unsupported = [c for c in jumps[0] if c.x < left or c.x > right]
        if len(unsupported) != 1 or unsupported[0] in (wider.candles[0], wider.candles[-1]): return None  # fmt: skip # noqa: E701
        wider = replace(
            wider,
            candles=tuple(None if c is unsupported[0] else c for c in wider.candles),
        )
    # A smooth-looking neighboring panel can share the same pitch and scale.
    # Check each extension separately, using only measured close/open pairs.
    left_steps, right_steps = [], []
    for a, b in zip(wider.candles, wider.candles[1:], strict=False):
        if not a or not b: continue  # fmt: skip # noqa: E701
        if a.x < left: left_steps.append(abs(a.close - b.open))  # fmt: skip # noqa: E701
        if b.x > right: right_steps.append(abs(a.close - b.open))  # fmt: skip # noqa: E701
    for extended, steps in (
        (any(c.x < left for c in extra), left_steps),
        (any(c.x > right for c in extra), right_steps),
    ):
        if not extended: continue  # fmt: skip # noqa: E701
        if len(steps) < 3 or 2 * sum(step <= 1 for step in steps) < len(steps): return None  # fmt: skip # noqa: E701
    mask = tuple(c is not None for c in wider.candles)
    if not all(mask) and not supported_observations(mask): return None  # fmt: skip # noqa: E701
    return wider
