from math import sqrt


def l2_distance(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        raise ValueError("vectors must have the same dimension")
    return sqrt(
        sum(
            (left_value - right_value) ** 2
            for left_value, right_value in zip(left, right, strict=True)
        )
    )


def distance_to_similarity(distance: float) -> float:
    return 1.0 / (1.0 + max(distance, 0.0))
