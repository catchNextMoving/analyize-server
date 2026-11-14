"""Merge PostgreSQL retrieval lanes before mapping rows to domain candidates."""

from itertools import zip_longest
from typing import Any


def row_identity(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row["market_symbol_id"],
        row["interval_code"],
        row["window_start_time"],
        row["feature_version"],
        row["window_size"],
    )


def fuse_rows(lanes: list[list[dict[str, Any]]], limit: int) -> list[dict[str, Any]]:
    """Fuse by within-lane rank; distances across dimensions are incomparable."""

    selected: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for rank_rows in zip_longest(*lanes):
        for row in rank_rows:
            if row is None: continue  # fmt: skip # noqa: E701
            identity = row_identity(row)
            if identity in seen: continue  # fmt: skip # noqa: E701
            seen.add(identity)
            selected.append(row)
            if len(selected) >= limit: return selected  # fmt: skip # noqa: E701
    return selected
