"""Compare the timing of quote turnover on a common fraction-of-window axis."""

import numpy as np

from app.candle_features.array_sampling import align_sample_axis

TURNOVER_BINS = 64


def cumulative_turnover(values):
    """Map one window or a batch to cumulative shares. Missing amounts stay unknown."""
    rows = np.asarray(values, dtype=float)
    peak = rows.max(axis=-1, keepdims=True)
    scaled = np.divide(rows, peak, out=np.zeros_like(rows), where=peak > 0)
    # Local scaling avoids both overflow and loss of tiny windows after a large trade.
    prefix = np.concatenate((np.zeros_like(peak), scaled.cumsum(axis=-1)), axis=-1)
    total = prefix[..., -1:]
    profile = align_sample_axis(prefix, TURNOVER_BINS + 1)
    np.divide(profile, total, out=profile, where=total > 0)
    return np.where(np.isfinite(peak), profile, np.nan)


def turnover_penalty(query, candidate):
    """A traded and a fully inactive window cannot match on the turnover channel."""
    query = np.asarray(query)
    difference = np.abs(candidate - query)
    timing = 0.45 * np.trapezoid(difference, dx=1 / TURNOVER_BINS, axis=-1)
    return np.where((query[..., -1] > 0) != (candidate[..., -1] > 0), 1.0, timing)


def active_price_error(
    query_prices, candidate_prices, query_turnover, candidate_turnover
):
    query = align_sample_axis(np.asarray(query_prices), TURNOVER_BINS)
    candidate = align_sample_axis(np.asarray(candidate_prices), TURNOVER_BINS)
    ohlc_error = np.abs(candidate - query).mean(axis=-2)
    mass = (np.diff(query_turnover) + np.diff(candidate_turnover, axis=-1)) * 0.5
    return np.sum(ohlc_error * mass, axis=-1)
