"""Timing and prominence of upper and lower turns on a measured OHLC axis."""

import numpy as np

from app.candle_features.array_sampling import align_sample_axis

TRACE_SHARE = 0.70
TURN_SHARE = 0.30
_TURN_POINTS = 64
_PROFILE_POINTS = 96
_PROFILE_BINS = 8


def price_profile(channels):
    """Sample normalized OHLC paths and preserve native highs and lows in eight bins."""
    prices = np.asarray(channels, dtype=float)
    if prices.ndim == 2: prices = prices[:, None, :]  # fmt: skip # noqa: E701
    low = prices[2].min(axis=-1, keepdims=True)
    span = prices[1].max(axis=-1, keepdims=True) - low
    normalized = np.divide(
        prices - low, span, out=np.full_like(prices, 0.5), where=span > 0
    )

    length = prices.shape[-1]
    bins = min(_PROFILE_BINS, length)
    width, remainder = divmod(length, bins)
    indices = np.arange(bins)
    starts = indices * width + np.minimum(indices, remainder)
    envelope = np.stack(
        (
            np.maximum.reduceat(normalized[1], starts, axis=-1),
            np.minimum.reduceat(normalized[2], starts, axis=-1),
        )
    )
    return align_sample_axis(normalized, _PROFILE_POINTS), align_sample_axis(
        envelope, _PROFILE_BINS
    )


def measured_profile_error(expected, candidate_channels, turn_error):
    paths, envelope = price_profile(candidate_channels)
    path_rms = np.sqrt(np.mean((paths - expected[0]) ** 2, axis=(0, 2)))
    envelope_rms = np.sqrt(np.mean((envelope - expected[1]) ** 2, axis=(0, 2)))
    # Retain the turning-point contribution of the existing price score.
    return np.minimum(
        1.0, 0.82 * (0.70 * path_rms + 0.30 * envelope_rms) + 0.18 * turn_error
    )


def landmarks(series) -> tuple[np.ndarray, np.ndarray]:
    values = align_sample_axis(np.atleast_2d(series), _TURN_POINTS)
    padded = np.pad(values, ((0, 0), (2, 2)), mode="edge")
    smoothed = (
        sum(
            weight * padded[:, i : i + _TURN_POINTS]
            for i, weight in enumerate((1, 2, 3, 2, 1))
        )
        / 9
    )
    time = np.linspace(0, 1, _TURN_POINTS)
    trend = smoothed[:, :1] * (1 - time) + smoothed[:, -1:] * time
    displacement = smoothed - trend
    signed = np.stack((displacement, -displacement), axis=1)
    prominence = signed.max(axis=-1)
    # A weighted center gives neighboring equal peaks a stable time position.
    mass = np.maximum(0, signed - 0.85 * prominence[:, :, None]) ** 2
    total = mass.sum(axis=-1)
    position = np.divide(
        (mass * time).sum(axis=-1), total, out=np.full_like(total, 0.5), where=total > 0
    )
    return prominence, position


def landmark_error(
    query: tuple[np.ndarray, np.ndarray], candidate: tuple[np.ndarray, np.ndarray]
) -> np.ndarray:
    query_height, query_time = query
    candidate_height, candidate_time = candidate
    timing = np.minimum(query_height, candidate_height) * abs(
        query_time - candidate_time
    )
    amplitude = 0.5 * abs(query_height - candidate_height)
    return (timing + amplitude).sum(axis=1) / np.maximum(
        0.15, np.maximum(query_height, candidate_height).sum(axis=1)
    )
