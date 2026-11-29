from typing import Any

from app.candle_features.models import (
    SUPPORTED_WINDOW_SIZES,
)
from app.similarity_search.models import SearchOptions


def _feature_table_name(window_size: int) -> str:
    return {
        12: "chart_window_feature_fixed_12",
        24: "chart_window_feature_fixed_24",
        48: "chart_window_feature_fixed_48",
        72: "chart_window_feature_fixed_72",
        96: "chart_window_feature_fixed_96",
        120: "chart_window_feature_fixed_120",
        144: "chart_window_feature_fixed_144",
    }[window_size]


def _price_feature_table_name(window_size: int) -> str:
    if window_size not in SUPPORTED_WINDOW_SIZES: raise ValueError(f"unsupported window_size: {window_size}")  # fmt: skip # noqa: E701
    return f"chart_window_price_feature_v2_{window_size}"


def _placeholders(value_count: int) -> str: return ", ".join(["%s"] * value_count)  # fmt: skip


def _vector_literal(values: list[float]) -> str:
    return "[" + ",".join(str(float(value)) for value in values) + "]"


def _classification_filters(
    options: SearchOptions, *, table_alias: str | None = None
) -> tuple[list[str], list[Any]]:
    conditions: list[str] = []
    params: list[Any] = []
    prefix = f"{table_alias}." if table_alias else ""
    for column, values in (
        ("asset_class", options.asset_classes),
        ("instrument_type", options.instrument_types),
        ("product_form", options.product_forms),
    ):
        if not values: continue  # fmt: skip # noqa: E701
        conditions.append(f"{prefix}{column} in ({_placeholders(len(values))})")
        params.extend(values)
    return conditions, params
