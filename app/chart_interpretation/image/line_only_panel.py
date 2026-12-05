"""Identify bare grid and line plots on a uniform background before candle segmentation."""


def line_only_panel(cv2, np, image) -> bool:
    # Use the original frame. Cropping a candle chart to just its indicator
    # would make the indicator look like a complete single-line plot.
    border = np.concatenate((image[0], image[-1], image[:, 0], image[:, -1]))
    background = np.median(border, axis=0)
    if np.quantile(np.max(np.abs(border - background), axis=1), 0.85) > 12: return False  # fmt: skip # noqa: E701
    delta = cv2.absdiff(image, tuple(float(round(c)) for c in background))
    strength = np.max(delta, axis=2)
    _, ink = cv2.threshold(strength, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    x, y, width, height = cv2.boundingRect(ink)
    if width < 80 or height < 16: return False  # fmt: skip # noqa: E701
    ink = ink[y : y + height, x : x + width]
    columns = np.count_nonzero(ink, axis=0)
    if np.count_nonzero(columns) < 0.985 * width:
        return _isolated_vertical_strokes(np, ink, columns)
    if _continuous_stroke(np, ink, columns): return True  # fmt: skip # noqa: E701

    rows = np.count_nonzero(ink, axis=1)
    if np.sum(columns >= 0.45 * height) < 8 or np.sum(rows >= 0.45 * width) < 2: return False  # fmt: skip # noqa: E701

    # Repair small JPEG breaks along each axis. A grid must account for
    # effectively all foreground; separate candles superimposed on it remain evidence.
    def rules(axis, length):
        def kernel(n): return np.ones((n, 1) if axis == 0 else (1, n), np.uint8)  # fmt: skip

        joined = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, kernel(9))
        return cv2.morphologyEx(joined, cv2.MORPH_OPEN, kernel(length))

    vertical = rules(0, max(12, int(height * 0.55)))
    horizontal = rules(1, max(32, int(width * 0.50)))

    def runs(mask): return np.count_nonzero(np.diff(np.r_[False, mask, False])) // 2  # fmt: skip

    if runs(vertical.any(axis=0)) < 8 or runs(horizontal.any(axis=1)) < 2: return False  # fmt: skip # noqa: E701
    covered = cv2.dilate(vertical | horizontal, np.ones((3, 3), np.uint8))
    residual = cv2.countNonZero(ink & ~covered)
    return residual <= min(20, 0.002 * int(columns.sum()))


def _isolated_vertical_strokes(np, ink, columns) -> bool:
    # Some high/low plots contain only widely separated vertical strokes. A
    # narrow candle with even a single wider body row breaks the rectangle.
    edges = np.flatnonzero(np.diff(np.r_[False, columns > 0, False]))
    starts, ends = edges[::2], edges[1::2]
    if len(starts) < 8: return False  # fmt: skip # noqa: E701
    widths = ends - starts
    if widths.max() > 2 or widths.min() != widths.max(): return False  # fmt: skip # noqa: E701
    if np.min(starts[1:] - ends[:-1]) < max(5, 3 * widths[0]): return False  # fmt: skip # noqa: E701
    top = ink.argmax(axis=0)
    bottom = ink.shape[0] - 1 - ink[::-1].argmax(axis=0)
    occupied = columns > 0
    return bool(
        np.all((bottom - top + 1)[occupied] == columns[occupied])
        and np.array_equal(top[starts], top[ends - 1])
        and np.array_equal(bottom[starts], bottom[ends - 1])
    )


def _continuous_stroke(np, ink, columns) -> bool:
    height, width = ink.shape
    present = columns > 0
    top = ink.argmax(axis=0)
    bottom = height - 1 - ink[::-1].argmax(axis=0)
    thickness = bottom - top + 1
    if np.mean((thickness - columns)[present]) > 0.15: return False  # fmt: skip # noqa: E701
    # A protruding wick is wider vertically than both neighboring columns.
    peak = np.minimum(top[:-2] - top[1:-1], top[2:] - top[1:-1])
    trough = np.minimum(bottom[1:-1] - bottom[:-2], bottom[1:-1] - bottom[2:])
    interior = present[:-2] & present[1:-1] & present[2:]
    if np.count_nonzero((np.maximum(peak, trough) >= 3) & interior) > 1: return False  # fmt: skip # noqa: E701
    radius = max(2, min(6, round(width / 150)))
    center = (bottom + top) / 2
    valid = present[radius:-radius] & present[: -2 * radius] & present[2 * radius :]
    slope = (center[2 * radius :] - center[: -2 * radius]) / (2 * radius)
    normal_width = (thickness[radius:-radius] / np.hypot(1, slope))[valid]
    return bool(
        normal_width.size
        and normal_width.max() <= 9
        and np.quantile(normal_width, 0.99) <= 7
    )
