"""Vectorized aligned RMS for a sequence of overlapping native windows."""

import numpy as np


def aligned_rms_by_start(series, expected, size):
    """Squared aligned error is a sum of sliding dot products over native bars."""
    # Centering reduces cancellation for flat and near-identical shapes.
    center = expected.mean()
    series = series - center
    expected = expected - center
    length = len(expected)
    if size == length:
        linear = expected
        squares = np.correlate(series * series, np.ones(size), mode="valid")
    else:
        positions = np.arange(length) * ((size - 1) / (length - 1))
        left = positions.astype(int)
        right = np.minimum(left + 1, size - 1)
        right_weight = positions - left
        left_weight = 1 - right_weight

        def distribute(left_values, right_values):
            return np.bincount(left, weights=left_values, minlength=size) + np.bincount(
                right, weights=right_values, minlength=size
            )

        # Interpolating a native pair uses a*x + b*y. Its square contributes
        # a²*x², b²*y² and 2ab*xy to the corresponding sliding sums.
        linear = distribute(left_weight * expected, right_weight * expected)
        diagonal = distribute(left_weight**2, right_weight**2)
        adjacent = np.bincount(
            left, weights=2 * left_weight * right_weight, minlength=size
        )[:-1]
        squares = np.correlate(series * series, diagonal, mode="valid") + np.correlate(
            series[:-1] * series[1:], adjacent, mode="valid"
        )
    error = (
        squares
        + np.dot(expected, expected)
        - 2 * np.correlate(series, linear, mode="valid")
    )
    return np.sqrt(np.maximum(0.0, error / length))
