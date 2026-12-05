"""Bound the native mixed score using sliding moments of the aligned candles."""

from math import log1p
from statistics import pstdev

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from app.candle_features.encoding import resample_series
from app.core.deadline import remaining_timeout_seconds
from app.similarity_search.adapters.price_history_bounds import (
    _rolling_extreme,
    log_price_columns,
)
from app.similarity_search.adapters.projected_weighted_scores import _aligned
from app.similarity_search.adapters.sliding_distances import aligned_rms_by_start
from app.similarity_search.scoring_v2 import DIRECTION_POINTS
from app.similarity_search.turnover import cumulative_turnover, turnover_penalty


class AlignedMoments:
    """Each aligned point is a linear combination of two adjacent native bars."""

    def __init__(self, size, length):
        self.size = size
        positions = np.arange(length) * ((size - 1) / (length - 1))
        left = positions.astype(int)
        right = np.minimum(left + 1, size - 1)
        b = positions - left
        a = 1 - b

        def kernel(x, y):
            return (
                np.bincount(left, weights=x, minlength=size)
                + np.bincount(right, weights=y, minlength=size)
            ) / length

        self.mean = kernel(a, b)
        self.square = kernel(a * a, b * b)
        self.cross = np.bincount(left, weights=2 * a * b, minlength=size)[:-1] / length
        self.cross_needed = np.any(self.cross)
        self.left, self.right, self.a, self.b, self.length = left, right, a, b, length
        self.roundoff = 64 * np.finfo(float).eps * (length + size)

    def linear_kernel(self, query):
        return (
            np.bincount(self.left, weights=self.a * query, minlength=self.size)
            + np.bincount(self.right, weights=self.b * query, minlength=self.size)
        ) / self.length

    def moments(self, values):
        mean = np.correlate(values, self.mean)
        second = np.correlate(values * values, self.square)
        if self.cross_needed: second += np.correlate(values[:-1] * values[1:], self.cross)  # fmt: skip # noqa: E701
        return mean, second


class NormalizedDistance:
    def __init__(self, alignment, query):
        self.alignment = alignment
        self.kernel = alignment.linear_kernel(query)
        self.mean = query.mean()
        self.second = np.mean(query**2)
        self.flat = np.mean((0.5 - query) ** 2)

    def squared_lower(self, values, bottom, height, moments):
        mean, second = moments
        cross = np.correlate(values, self.kernel)
        square = (
            second
            + bottom * (bottom - 2 * mean)
            - 2 * height * (cross - bottom * self.mean)
            + height**2 * self.second
        )
        # All inputs have been centered within this block. Relax the expanded
        # square before division, including cancellation at very small spans.
        scale = np.maximum(np.maximum(np.abs(bottom), height), np.max(np.abs(values)))
        square -= self.alignment.roundoff * scale**2
        varying = height > np.sqrt(np.finfo(float).tiny)
        return np.divide(
            np.maximum(0, square),
            height**2,
            out=np.where(height == 0, self.flat, 0.0),
            where=varying,
        )


class MixedHistoryBlock:
    def __init__(self, prices, quotes):
        self.logs = log_price_columns(prices)
        opening, high, low, closing = prices
        width = high - low
        self.structure = [
            np.divide(x, width, out=np.zeros_like(x), where=width > 0)
            for x in (
                closing - opening,
                high - np.maximum(opening, closing),
                np.minimum(opening, closing) - low,
            )
        ]
        self.quotes = quotes
        self.volume = None if quotes is None else np.fromiter(map(log1p, quotes), float)


class MixedHistoryBounds:
    def __init__(self, feature, pattern, size):
        self.size = size
        self.pattern = pattern
        length = max(size, feature.window_size)
        chart_len = max(size, len(pattern.columns[0]))
        self.native = AlignedMoments(size, length)
        self.chart_alignment = (
            self.native if length == chart_len else AlignedMoments(size, chart_len)
        )
        self.structure = [
            _aligned(np.asarray(feature.vector[i::4]), length) for i in (1, 2, 3)
        ]
        close = np.asarray(feature.vector[::4])
        self.close = NormalizedDistance(self.native, _aligned(close, length))
        self.chart = [
            NormalizedDistance(
                self.chart_alignment, _aligned(np.asarray(col), chart_len)
            )
            for col in pattern.columns
        ]
        self.volume = (
            NormalizedDistance(
                self.chart_alignment,
                _aligned(np.asarray(pattern.quote_pattern), chart_len),
            )
            if pattern.quote_pattern is not None
            else None
        )
        self.std = (
            pstdev(resample_series(list(pattern.log_close_pattern), chart_len))
            if pattern.log_close_pattern is not None
            else None
        )
        positions = np.arange(DIRECTION_POINTS) * ((size - 1) / (DIRECTION_POINTS - 1))
        self.left = positions.astype(int)
        self.frac = positions - self.left
        self.turns = np.diff(_aligned(close, DIRECTION_POINTS))

    def upper_scores(self, block, *, valid_starts=None, cutoff=-np.inf):
        size = self.size
        logs = block.logs
        # A common origin cancels in both OHLC normalizations.
        columns = logs - logs[3, 0]
        closing = columns[3]
        count = len(closing) - size + 1
        w = self.pattern.weights
        error = np.zeros(count)
        denominator = np.full(
            count, w.price_shape + w.candle_shape + w.wick, dtype=float
        )
        cm = self.chart_alignment.moments(closing)
        if w.price_shape:
            low = _rolling_extreme(logs[2], size, np.minimum)
            span = _rolling_extreme(logs[1], size, np.maximum) - low
            cmin = _rolling_extreme(logs[3], size, np.minimum)
            cspan = _rolling_extreme(logs[3], size, np.maximum) - cmin
            close_moments = (
                cm
                if self.native is self.chart_alignment
                else self.native.moments(closing)
            )
            close_error = self.close.squared_lower(
                closing, cmin - logs[3, 0], cspan, close_moments
            )
            squared = sum(
                metric.squared_lower(
                    series,
                    low - logs[3, 0],
                    span,
                    cm if i == 3 else self.chart_alignment.moments(series),
                )
                for i, (metric, series) in enumerate(
                    zip(self.chart, columns, strict=True)
                )
            )

            def point(i): return np.divide(logs[3,i:i+count]-cmin,cspan,out=np.full(count,.5),where=cspan>0)  # fmt: skip

            previous = point(0)
            turns = np.zeros(count)
            for i, b, expected in zip(
                self.left[1:], self.frac[1:], self.turns, strict=True
            ):
                current = point(i)
                if b: current = current*(1-b) + point(min(i+1,size-1))*b  # fmt: skip # noqa: E701
                turns += np.minimum(1, np.abs(current - previous - expected))
                previous = current
            # Cover centering differences relative to scalar log normalization.
            tol = 32 * np.finfo(float).eps * max(1.0, float(np.abs(logs).max()))

            def relaxed(value, actual):
                return np.where(
                    actual == 0,
                    value,
                    np.maximum(
                        0, value - tol / np.maximum(actual, np.finfo(float).tiny)
                    ),
                )

            error += w.price_shape * (
                0.10 * relaxed(np.sqrt(close_error), cspan)
                + 0.60 * relaxed(np.sqrt(squared / 4), span)
                + 0.10 * turns / len(self.turns)
            )
        for series, query, weight in zip(
            block.structure,
            self.structure,
            (w.candle_shape / 2, w.wick / 2, w.wick / 2),
            strict=True,
        ):
            if weight:
                rms = aligned_rms_by_start(series, query, size)
                error += weight * np.sqrt(
                    np.maximum(0, rms**2 - 4 * self.native.roundoff)
                )
        if w.volume_pattern and self.volume is not None:
            values = block.volume
            valid = np.isfinite(values)
            known = _rolling_extreme(valid, size, np.minimum)
            values = np.where(valid, values, 0.0)
            floor = _rolling_extreme(values, size, np.minimum)
            height = _rolling_extreme(values, size, np.maximum) - floor
            squared = self.volume.squared_lower(
                values, floor, height, self.chart_alignment.moments(values)
            )
            volume_error = np.minimum(1.0, np.sqrt(squared))
            error += w.volume_pattern * known * volume_error
            denominator += w.volume_pattern * known
        if w.volatility and self.std is not None:
            mean, second = cm
            variance = second - mean**2
            delta = self.chart_alignment.roundoff * np.max(np.abs(closing)) ** 2
            slack = (
                32
                * np.finfo(float).eps
                * max(
                    1.0,
                    np.abs(logs[3]).max(),
                    max(map(abs, self.pattern.log_close_pattern)),
                )
            )
            lo = np.maximum(0, np.sqrt(np.maximum(0, variance - delta)) - slack)
            hi = np.sqrt(np.maximum(0, variance + delta)) + slack
            nearest = np.clip(self.std, lo, hi)
            error += (
                w.volatility
                * np.abs(self.std - nearest)
                / np.maximum(np.maximum(self.std, nearest), 1e-12)
            )
            denominator += w.volatility
        upper = 1 - np.divide(
            error, denominator, out=np.ones(count), where=denominator > 0
        )
        if (
            w.volume_pattern
            and self.volume is not None
            and self.pattern.turnover_cdf is not None
        ):
            competitive = known & (upper + 1e-6 >= cutoff)
            if valid_starts is not None: competitive &= valid_starts  # fmt: skip # noqa: E701
            starts = np.flatnonzero(competitive)
            windows = sliding_window_view(block.quotes, size)
            for offset in range(0, len(starts), 256):
                remaining_timeout_seconds(1.0)
                ix = starts[offset : offset + 256]
                penalty = turnover_penalty(
                    self.pattern.turnover_cdf, cumulative_turnover(windows[ix])
                )
                # The scalar component has a zero floor. Clamp the combined loss,
                # even when the base RMS is only a lower bound.
                upper[ix] -= (
                    w.volume_pattern
                    * np.minimum(1.0 - volume_error[ix], penalty)
                    / denominator[ix]
                )
        return upper
