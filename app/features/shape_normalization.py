from app.domain.models import CandleFeaturePoint


_IMAGE_PRICE_CURVE_EXPONENT = 0.58


def fill_missing_feature_points(
    points: list[CandleFeaturePoint | None],
) -> list[CandleFeaturePoint]:
    valid_indices = [index for index, point in enumerate(points) if point is not None]
    if not valid_indices:
        return []

    filled: list[CandleFeaturePoint] = []
    previous_valid_index: int | None = None
    next_valid_position = 0
    for index, point in enumerate(points):
        while (
            next_valid_position < len(valid_indices)
            and valid_indices[next_valid_position] < index
        ):
            previous_valid_index = valid_indices[next_valid_position]
            next_valid_position += 1

        if point is not None:
            filled.append(point)
            previous_valid_index = index
            if (
                next_valid_position < len(valid_indices)
                and valid_indices[next_valid_position] == index
            ):
                next_valid_position += 1
            continue

        next_valid_index = (
            valid_indices[next_valid_position]
            if next_valid_position < len(valid_indices)
            else None
        )
        if previous_valid_index is None:
            assert next_valid_index is not None
            next_point = points[next_valid_index]
            assert next_point is not None
            filled.append(next_point)
            continue
        if next_valid_index is None:
            previous_point = points[previous_valid_index]
            assert previous_point is not None
            filled.append(previous_point)
            continue

        previous_point = points[previous_valid_index]
        next_point = points[next_valid_index]
        assert previous_point is not None
        assert next_point is not None
        ratio = (index - previous_valid_index) / (next_valid_index - previous_valid_index)
        filled.append(_interpolate_feature_point(previous_point, next_point, ratio))
    return filled


def normalize_feature_price_levels(
    points: list[CandleFeaturePoint],
) -> list[CandleFeaturePoint]:
    if not points:
        return []
    min_price = min(point.price_level for point in points)
    max_price = max(point.price_level for point in points)
    if max_price == min_price:
        normalized_prices = [0.5 for _point in points]
    else:
        normalized_prices = [
            (point.price_level - min_price) / (max_price - min_price)
            for point in points
        ]
    curved_prices = [image_price_level(price) for price in normalized_prices]
    return [
        CandleFeaturePoint(
            price_level=float(normalized_price),
            signed_body_ratio=point.signed_body_ratio,
            upper_wick_ratio=point.upper_wick_ratio,
            lower_wick_ratio=point.lower_wick_ratio,
            volume_ratio=point.volume_ratio,
        )
        for point, normalized_price in zip(points, curved_prices, strict=True)
    ]


def image_price_level(price_level: float) -> float:
    return _clamp(price_level, 0.0, 1.0) ** _IMAGE_PRICE_CURVE_EXPONENT


def _interpolate_feature_point(
    left: CandleFeaturePoint,
    right: CandleFeaturePoint,
    ratio: float,
) -> CandleFeaturePoint:
    return CandleFeaturePoint(
        price_level=_lerp(left.price_level, right.price_level, ratio),
        signed_body_ratio=_lerp(left.signed_body_ratio, right.signed_body_ratio, ratio),
        upper_wick_ratio=_lerp(left.upper_wick_ratio, right.upper_wick_ratio, ratio),
        lower_wick_ratio=_lerp(left.lower_wick_ratio, right.lower_wick_ratio, ratio),
    )


def _lerp(left: float, right: float, ratio: float) -> float:
    return left + (right - left) * ratio


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, value))
