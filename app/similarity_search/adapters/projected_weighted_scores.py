"""Screen mixed-weight searches at native resolution before re-reading raw finalists."""

from math import log, log1p

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from app.candle_features.array_sampling import align_sample_axis as _aligned
from app.candle_features.encoding import resample_series
from app.core.deadline import remaining_timeout_seconds
from app.similarity_search.image_price_shape import (
    TRACE_SHARE,
    TURN_SHARE,
    landmark_error,
    landmarks,
    measured_profile_error,
    price_profile,
)
from app.similarity_search.observed_prices import ObservedPricePattern
from app.similarity_search.scoring_v2 import DIRECTION_POINTS
from app.similarity_search.turnover import (
    active_price_error,
    cumulative_turnover,
    turnover_penalty,
)


def _normalized(rows):
    low = rows.min(axis=1, keepdims=True)
    span = rows.max(axis=1, keepdims=True) - low
    return np.divide(rows - low, span, out=np.full(rows.shape, 0.5), where=span > 0)


def _rms(rows, expected): return np.sqrt(np.mean((rows - expected)**2, axis=1))  # fmt: skip


def _elastic_envelope(query, size, band, penalty):
    """For each native point, bound the query values a legal DTW path can visit."""
    rows, cols = max(size, len(query)), min(size, len(query))
    radius = max(0.5, np.floor((cols - 1) * band))
    centers = np.arange(rows) * (cols - 1) / (rows - 1)
    allowed = np.abs(centers[:, None] - np.arange(cols)) <= radius + 1e-10
    if size < len(query): allowed = allowed.T  # fmt: skip # noqa: E701
    low = np.where(allowed, query, np.inf).min(axis=1)
    high = np.where(allowed, query, -np.inf).max(axis=1)
    low[0] = high[0] = query[0]
    low[-1] = high[-1] = query[-1]
    # The scalar DP subtracts the mandatory length-difference penalty. Bound
    # its floating-point addition/subtraction error before taking the root.
    slack = (16 * np.finfo(float).eps * (rows + cols) ** 2) * max(1.0, penalty)
    return low, high, slack


def weighted_projection_scores(
    columns, quotes, pattern, feature, size, valid, *, alignment=None
):
    """With the serving alignment policy, bound every active scalar V2 component."""
    if feature.image_price_mask and pattern.measured_image:
        expected = ObservedPricePattern(pattern.columns, feature.image_price_mask)
        logs = [
            sliding_window_view(np.fromiter(map(log, col), float), size)
            for col in columns
        ]
        scores = np.full(len(valid), -np.inf)
        starts = np.flatnonzero(valid)
        weights = pattern.weights
        total = weights.price_shape + weights.candle_shape + weights.wick
        for offset in range(0, len(starts), 128):
            remaining_timeout_seconds(1.0)
            indices = starts[offset : offset + 128]
            price, body, wick = expected.similarities(
                np.stack([col[indices] for col in logs])
            )
            scores[indices] = (
                weights.price_shape * price
                + weights.candle_shape * body
                + weights.wick * wick
            ) / total
        return scores
    upper_bound = alignment is not None
    opening, high, low, closing = columns
    widths = high - low

    def ratio(delta): return np.divide(delta,widths,out=np.zeros_like(widths),where=widths>0)  # fmt: skip

    body, upper, lower = [
        sliding_window_view(x, size)
        for x in (
            ratio(closing - opening),
            ratio(high - np.maximum(opening, closing)),
            ratio(np.minimum(opening, closing) - low),
        )
    ]
    length = max(size, feature.window_size)
    query_close, query_body, query_upper, query_lower = [
        _aligned(np.asarray(feature.vector[i::4]), length) for i in range(4)
    ]
    # Near a flat trace, even a one-ulp difference before normalization can
    # change a component substantially. Use the scalar scorer's log functions
    # whenever these values are used to rule a window out.
    prices = [
        sliding_window_view(
            np.fromiter(map(log, x), float) if upper_bound else np.log(x), size
        )
        for x in columns
    ]
    volume = (
        sliding_window_view(
            np.fromiter(map(log1p, quotes), float) if upper_bound else np.log1p(quotes),
            size,
        )
        if pattern.quote_pattern is not None
        else None
    )
    raw_turnover = (
        sliding_window_view(quotes, size) if pattern.turnover_cdf is not None else None
    )
    chart_length = max(size, len(pattern.columns[0]))
    chart = (
        [_aligned(np.asarray(column), chart_length) for column in pattern.columns]
        if len(pattern.columns) == 4
        else None
    )
    query_volume = (
        _aligned(np.asarray(pattern.quote_pattern), chart_length)
        if volume is not None
        else None
    )
    query_std = pattern.log_price_std
    if query_std is not None and size > len(pattern.columns[0]):
        query_std = (
            _aligned(np.asarray(pattern.log_close_pattern), chart_length).std()
            if pattern.log_close_pattern is not None
            else None
        )
    query_landmarks = landmarks(pattern.columns[3]) if pattern.measured_image else None
    measured_profile = (
        price_profile(pattern.columns)
        if pattern.measured_image
        and len(pattern.columns) == 4
        and len(pattern.columns[0]) == feature.window_size
        and pattern.weights.price_shape
        else None
    )
    direction = np.diff(resample_series(list(feature.vector[::4]), DIRECTION_POINTS))
    positions = np.arange(DIRECTION_POINTS) * ((size - 1) / (DIRECTION_POINTS - 1))
    left = positions.astype(int)
    right = np.minimum(size - 1, left + 1)
    fraction = positions - left
    weights = pattern.weights
    envelope = (
        _elastic_envelope(np.asarray(feature.vector[::4]), size, *alignment)
        if upper_bound and weights.price_shape
        else None
    )
    base_weight = weights.price_shape + weights.candle_shape + weights.wick
    scores = np.full(len(valid), -np.inf)
    starts = np.flatnonzero(valid)
    for offset in range(0, len(starts), 512):
        remaining_timeout_seconds(1.0)
        ix = starts[offset : offset + 512]
        log_close = prices[3][ix]
        error = np.zeros(len(ix))
        active = np.full(len(ix), base_weight, dtype=float)
        if weights.price_shape:
            close = _normalized(log_close)
            if envelope is not None:
                bottom, top, slack = envelope
                # Every native point must match at least one query point. Any
                # additional path visits and nonmandatory warps cost >= 0.
                outside = np.maximum(np.maximum(bottom - close, close - top), 0)
                elastic_lower_bound = np.sqrt(
                    np.maximum(0, np.sum(outside**2, axis=1) - slack) / length
                )
                error += (
                    weights.price_shape * 0.2 * np.minimum(1.0, elastic_lower_bound)
                )
            close_error = _rms(_aligned(close, length), query_close)
            chart_error = close_error
            if chart is not None:
                bottom = prices[2][ix].min(axis=1, keepdims=True)
                height = prices[1][ix].max(axis=1, keepdims=True) - bottom
                squared = np.zeros(len(ix))
                for series, expected in zip(prices, chart, strict=True):
                    x = series[ix]
                    x = np.divide(
                        x - bottom, height, out=np.full(x.shape, 0.5), where=height > 0
                    )
                    squared += np.mean(
                        (_aligned(x, chart_length) - expected) ** 2, axis=1
                    )
                chart_error = np.sqrt(squared / 4)
                if query_landmarks is not None:
                    chart_close = np.divide(
                        log_close - bottom,
                        height,
                        out=np.full_like(log_close, 0.5),
                        where=height > 0,
                    )
                    turn_error = landmark_error(query_landmarks, landmarks(chart_close))
                    chart_error = TRACE_SHARE * chart_error + TURN_SHARE * turn_error
            aligned = close[:, left] * (1 - fraction) + close[:, right] * fraction
            direction_error = np.minimum(
                1, np.abs(np.diff(aligned, axis=1) - direction)
            ).mean(axis=1)
            error += weights.price_shape * (
                0.10 * close_error + 0.60 * chart_error + 0.10 * direction_error
            )
            if measured_profile is not None:
                # At this point error contains only the price component, including
                # its elastic lower bound. Other channels keep their full weights.
                profile_error = measured_profile_error(
                    measured_profile, [series[ix] for series in prices], turn_error
                )
                error = 0.5 * error + 0.5 * weights.price_shape * profile_error
        if weights.candle_shape: error += weights.candle_shape * _rms(_aligned(body[ix],length),query_body)/2  # fmt: skip # noqa: E701
        if weights.wick:
            error += (
                weights.wick
                * (
                    _rms(_aligned(upper[ix], length), query_upper)
                    + _rms(_aligned(lower[ix], length), query_lower)
                )
                / 2
            )
        if volume is not None and weights.volume_pattern:
            sample = volume[ix]
            known = np.isfinite(sample).all(axis=1)
            volume_error = _rms(
                _aligned(_normalized(sample[known]), chart_length), query_volume
            )
            if raw_turnover is not None and known.any():
                indices = ix[known]
                profiles = cumulative_turnover(raw_turnover[indices])
                volume_error += turnover_penalty(pattern.turnover_cdf, profiles)
                if weights.volume_price_share and not upper_bound:
                    bottom = prices[2][indices].min(axis=1, keepdims=True)
                    height = prices[1][indices].max(axis=1, keepdims=True) - bottom
                    tracks = np.stack(
                        [
                            np.divide(
                                series[indices] - bottom,
                                height,
                                out=np.full((len(bottom), size), 0.5),
                                where=height > 0,
                            )
                            for series in prices
                        ],
                        axis=1,
                    )
                    volume_error += (
                        0.25
                        * weights.volume_price_share
                        * active_price_error(
                            pattern.columns, tracks, pattern.turnover_cdf, profiles
                        )
                    )
            error[known] += weights.volume_pattern * np.minimum(1.0, volume_error)
            active[known] += weights.volume_pattern
        if pattern.log_price_std is not None and weights.volatility:
            if query_std is not None:
                std = _aligned(log_close - log_close[:, :1], chart_length).std(axis=1)
                difference = np.abs(std - query_std)
                scale = np.maximum(np.maximum(std, query_std), 1e-12)
                if upper_bound:
                    # The scalar scorer interpolates uncentered logs. Account
                    # for interpolation and centering roundoff before pruning.
                    magnitude = np.maximum(
                        np.abs(log_close).max(axis=1),
                        max(map(abs, pattern.log_close_pattern)),
                    )
                    tolerance = 32 * np.finfo(float).eps * np.maximum(magnitude, 1.0)
                    difference = np.maximum(0.0, difference - tolerance)
                    scale = scale + tolerance
                error += weights.volatility * difference / scale
            active += weights.volatility
        scores[ix] = 1 - np.divide(
            error, active, out=np.ones_like(error), where=active > 0
        )
    return scores
