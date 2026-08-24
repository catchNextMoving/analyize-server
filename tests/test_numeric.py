import pytest

from app.domain.numeric import clamp, linear_slope


@pytest.mark.parametrize(
    ("value", "expected"),
    [(-1.0, 0.0), (0.25, 0.25), (2.0, 1.0)],
)
def test_clamp_preserves_shared_boundary_semantics(
    value: float,
    expected: float,
) -> None:
    assert clamp(value, 0.0, 1.0) == expected


def test_linear_slope_preserves_empty_single_and_series_semantics() -> None:
    assert linear_slope([]) == 0.0
    assert linear_slope([7.0]) == 0.0
    assert linear_slope([1.0, 3.0, 5.0, 7.0]) == pytest.approx(2.0)
