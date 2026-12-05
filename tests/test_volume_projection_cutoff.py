import numpy as np
import pytest

from app.similarity_search.adapters.postgres_projected_windows import _projected_scores
from app.similarity_search.models import ChannelPattern


@pytest.mark.parametrize(
    ("query_size", "native_size"),
    [(12, 12), (24, 24), (96, 72), (96, 96), (96, 120), (120, 144)],
)
@pytest.mark.parametrize(
    ("base", "amplitude"),
    [(0.0, 0.0), (0.0, 1e-305), (0.0, 0.1), (700.0, 1e-12), (300.0, 300.0)],
)
def test_projection_preserves_every_scalar_contender(
    query_size, native_size, base, amplitude
):
    rng = np.random.default_rng(9012)
    series = base + amplitude * rng.uniform(size=411)
    series[210] = np.nan
    q = rng.uniform(size=query_size)
    q = (q - q.min()) / (q.max() - q.min())
    pattern = ChannelPattern("volume_pattern", (tuple(q),))
    valid = rng.uniform(size=len(series) - native_size + 1) > 0.08
    exact = _projected_scores((series,), pattern, native_size, valid)
    for floor in (0.0, np.quantile(exact[valid], 0.85), exact[10], 0.999999):
        screened = _projected_scores((series,), pattern, native_size, valid, floor)
        expected = valid & (exact >= floor)
        np.testing.assert_array_equal(screened[expected], exact[expected])
        assert not np.any(np.isfinite(screened[~valid]))
