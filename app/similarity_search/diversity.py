"""Deterministic suppression of overlapping historical cases."""

from collections.abc import Iterable
from dataclasses import replace
from math import isfinite

from app.market_data.models import CandidateListingRecord
from app.market_data.shape_identity import shape_symbol
from app.shared.enums import CandleInterval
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

    ordered = sorted(
        results,
        key=lambda item: (-item.score, item.distance, item.candidate.candidate_id),
    )

    def window(result):
        candidate = result.candidate
        return (
            chart_identity(candidate.listing, candidate.interval),
            candidate.start_time,
            candidate.end_time,
        )

    selected = diverse_prefix(ordered, limit, window, max_overlap_fraction)
    return [replace(result, rank=rank) for rank, result in enumerate(selected, 1)]


def diverse_prefix(ordered, limit, window, fraction=0.5):
    selected = []
    chosen = {}
    for result in ordered:
        if len(selected)==limit: break  # fmt: skip # noqa: E701
        identity, start, end = window(result)
        earlier = chosen.setdefault(identity, [])
        if any(windows_overlap(start,end,a,b,fraction) for a,b in earlier): continue  # fmt: skip # noqa: E701
        earlier.append((start, end))
        selected.append(result)
    return selected


def overlaps_selected(
    candidate: CandidateSegment,
    selected: Iterable[CandidateSegment],
    max_overlap_fraction: float = 0.5,
) -> bool:
    for other in selected:
        if chart_identity(candidate.listing, candidate.interval) != chart_identity(other.listing, other.interval): continue  # fmt: skip # noqa: E701
        if windows_overlap(candidate.start_time, candidate.end_time, other.start_time, other.end_time, max_overlap_fraction): return True  # fmt: skip # noqa: E701
    return False


def windows_overlap(start, end, other_start, other_end, fraction=0.5) -> bool:
    overlap = min(end, other_end) - max(start, other_start)
    shorter = min(end - start, other_end - other_start)
    return overlap.total_seconds() > shorter.total_seconds() * fraction


def chart_identity(listing: CandidateListingRecord, interval: CandleInterval) -> tuple:
    if listing.asset_class.lower() == "crypto" and listing.exchange:
        return (
            listing.exchange.upper(),
            shape_symbol(listing.symbol, listing.exchange),
            interval,
        )
    return listing.listing_id, interval
