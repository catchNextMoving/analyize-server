"""Conservative price-shape bounds over consecutive native starts."""

from dataclasses import dataclass
from math import log

import numpy as np

from app.similarity_search.adapters.projected_weighted_scores import _aligned
from app.similarity_search.scoring_v2 import DIRECTION_POINTS


@dataclass(frozen=True)
class PriceBin:
    start: int
    kernel: np.ndarray
    expected: np.ndarray
    weight: float


def _bins(query, size):
    length = max(size, query.shape[-1])
    aligned = _aligned(query, length)
    positions = np.arange(length) * ((size - 1) / (length - 1))
    left = positions.astype(int)
    fraction = positions - left
    bins = []
    for indices in np.array_split(np.arange(length), min(8, length)):
        weights = np.bincount(
            left[indices], weights=1 - fraction[indices], minlength=size
        )
        weights += np.bincount(
            np.minimum(left[indices] + 1, size - 1),
            weights=fraction[indices],
            minlength=size,
        )
        first, last = np.flatnonzero(weights)[[0, -1]]
        bins.append(
            PriceBin(
                int(first),
                weights[first : last + 1] / len(indices),
                aligned[..., indices].mean(axis=-1),
                len(indices) / length,
            )
        )
    return bins


def _bin_error(series, bottom, span, bins, channel):
    n = len(bottom)
    # Cancellation in (raw weighted mean - minimum) matters for near-flat
    # windows. Relax the lower bound by the dot-product and normalization error.
    magnitude = max(1.0, float(np.max(np.abs(series))))
    error = np.zeros(n)
    for part in bins:
        kernel = part.kernel
        values = series[part.start : part.start + n + len(kernel) - 1]
        average = np.correlate(values, kernel, mode="valid")
        mean = np.divide(average - bottom, span, out=np.full(n, 0.5), where=span > 0)
        tolerance = np.divide(
            32 * (len(kernel) + 4) * np.finfo(float).eps * magnitude,
            span,
            out=np.zeros(n),
            where=span > 0,
        )
        difference = np.maximum(0, np.abs(mean - part.expected[channel]) - tolerance)
        error += part.weight * difference**2
    return error


def _rolling_extreme(values, size, operation):
    # A native window covers the suffix of one size-wide block and the
    # prefix of the next. Each input participates in two linear scans.
    padding = -len(values) % size
    blocks = np.pad(values, (0, padding), mode="edge").reshape(-1, size)
    prefixes = operation.accumulate(blocks, axis=1).ravel()
    suffixes = operation.accumulate(blocks[:, ::-1], axis=1)[:, ::-1].ravel()
    count = len(values) - size + 1
    return operation(suffixes[:count], prefixes[size - 1 : len(values)])


class PriceHistoryBounds:
    def __init__(self, feature, pattern, size):
        self.size = size
        close = np.asarray(feature.vector[::4])
        self.close_bins = _bins(close[None, :], size)
        self.chart_bins = _bins(np.asarray(pattern.columns), size)
        self.direction = np.diff(_aligned(close, DIRECTION_POINTS))

    def upper_scores(self, log_prices):
        low = _rolling_extreme(log_prices[2], self.size, np.minimum)
        span = _rolling_extreme(log_prices[1], self.size, np.maximum) - low
        closing = log_prices[3]
        cmin = _rolling_extreme(closing, self.size, np.minimum)
        cspan = _rolling_extreme(closing, self.size, np.maximum) - cmin
        close_error = _bin_error(log_prices[3], cmin, cspan, self.close_bins, 0)
        geometry = sum(
            _bin_error(column, low, span, self.chart_bins, i)
            for i, column in enumerate(log_prices)
        )
        pos = np.arange(DIRECTION_POINTS) * ((self.size - 1) / (DIRECTION_POINTS - 1))
        left = pos.astype(int)

        varying = cspan > 0

        def scaled(index):
            values = closing[index : index + len(cmin)] - cmin
            return np.divide(
                values, cspan, out=np.full_like(values, 0.5), where=varying
            )

        previous = scaled(0)
        turn_error = np.zeros_like(cmin)
        for index, fraction, expected in zip(
            left[1:], (pos - left)[1:], self.direction, strict=True
        ):
            current = scaled(index)
            if fraction: current = current * (1 - fraction) + scaled(min(index + 1, self.size - 1)) * fraction  # fmt: skip # noqa: E701
            turn_error += np.minimum(1, np.abs(current - previous - expected))
            previous = current
        turn_error /= len(self.direction)
        # Jensen's inequality summing each bin's squared mean error gives
        # a lower bound on native RMS. DTW contributes a nonnegative error.
        return (
            1
            - 0.10 * np.sqrt(close_error)
            - 0.60 * np.sqrt(geometry / 4)
            - 0.10 * turn_error
        )


def log_price_columns(columns):
    return np.asarray([np.fromiter(map(log, x), float, count=len(x)) for x in columns])
