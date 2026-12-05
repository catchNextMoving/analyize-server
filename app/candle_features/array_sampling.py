import numpy as np


def align_sample_axis(values: np.ndarray, length: int) -> np.ndarray:
    """Linearly interpolate the last axis with both endpoints fixed."""
    source = values.shape[-1]
    if source == length: return values  # fmt: skip # noqa: E701
    positions = np.arange(length) * ((source - 1) / (length - 1))
    left = positions.astype(int)
    fraction = positions - left
    return (
        values[..., left] * (1 - fraction)
        + values[..., np.minimum(left + 1, source - 1)] * fraction
    )
