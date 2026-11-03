"""Deterministic suppression of overlapping historical cases."""

from dataclasses import replace
from math import isfinite

from app.market_data.shape_identity import shape_symbol
from app.similarity_search.models import CandidateSegment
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
    if limit == 0:
        return selected
    for result in sorted(
        results,
        key=lambda item: (-item.score, item.distance, item.candidate.candidate_id),
    ):
        candidate = result.candidate
        duplicate = False
        for previous in selected:
            other = previous.candidate
            if _chart_identity(candidate) != _chart_identity(other):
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


def _chart_identity(candidate: CandidateSegment) -> tuple:
    listing = candidate.listing
    if listing.asset_class.lower() == "crypto" and listing.exchange:
        return (
            listing.exchange.upper(),
            shape_symbol(listing.symbol, listing.exchange),
            candidate.interval,
        )
    return listing.listing_id, candidate.interval
