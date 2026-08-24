from statistics import mean


def clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))


def linear_slope(values: list[float]) -> float:
    if len(values) < 2:
        return 0.0
    x_mean = (len(values) - 1) / 2
    y_mean = mean(values)
    numerator = sum(
        (index - x_mean) * (value - y_mean)
        for index, value in enumerate(values)
    )
    denominator = sum(
        (index - x_mean) ** 2
        for index in range(len(values))
    )
    return numerator / denominator if denominator else 0.0


__all__ = ["clamp", "linear_slope"]
