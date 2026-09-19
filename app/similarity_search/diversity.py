"""Deterministic suppression of overlapping historical cases."""

from dataclasses import replace
from math import isfinite

from app.similarity_search.ranking_models import RankedCandidate


def select_diverse_results(
    results: list[RankedCandidate],
    limit: int,
    *,
    max_overlap_fraction: float = 0.5,
) -> list[RankedCandidate]:
    if limit < 0:
        raise ValueError("limit must be non-negative")
    if not isfinite(max_overlap_fraction) or not 0 <= max_overlap_fraction <= 1:
        raise ValueError("max_overlap_fraction must be between 0 and 1")

    selected: list[RankedCandidate] = []
    for result in sorted(
        results,
        key=lambda item: (-item.score, item.distance, item.candidate.candidate_id),
    ):
        candidate = result.candidate
        duplicate = False
        for previous in selected:
            other = previous.candidate
            if (candidate.listing.listing_id, candidate.interval) != (
                other.listing.listing_id,
                other.interval,
            ):
                continue
            overlap = (
                min(candidate.end_time, other.end_time)
                - max(candidate.start_time, other.start_time)
            ).total_seconds()
            shorter = min(
                (candidate.end_time - candidate.start_time).total_seconds(),
                (other.end_time - other.start_time).total_seconds(),
            )
            if overlap > shorter * max_overlap_fraction:
                duplicate = True
                break
        if not duplicate:
            selected.append(replace(result, rank=len(selected) + 1))
            if len(selected) == limit:
                break
    return selected
