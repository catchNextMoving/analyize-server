"""Bounded deterministic retrieval policy for V2 sidecar search."""

from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import datetime
from itertools import chain
from math import ceil, log, sqrt
from statistics import mean, pstdev

from app.candle_features.encoding import (
    build_candle_window_feature,
    normalize_price_levels,
    resample_series,
)
from app.candle_features.models import (
    PER_CANDLE_FEATURE_COUNT,
    SUPPORTED_WINDOW_SIZES,
    WINDOW_STRIDES,
    WindowFeature,
)
from app.market_data.intervals import interval_duration
from app.market_data.models import Candle
from app.shared.enums import CandleInterval
from app.shared.numeric import linear_slope
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.models import (
    CandidateNeighborhood,
    CandidateSegment,
    SearchOptions,
)

MAX_WINDOW_LANES = 3
RETRIEVAL_OVERFETCH = 2

# Bound the number of first-pass scores and the native samples they represent.
MAX_NATIVE_WINDOWS = 3200
MAX_NATIVE_SAMPLES = 150_000

type RetrievalTargets = tuple[tuple[int, tuple[CandleInterval, ...]], ...]


def candidate_window_sizes(query_feature: WindowFeature) -> tuple[int, ...]:
    source_size = query_feature.window_size
    nearby = sorted(
        (size for size in SUPPORTED_WINDOW_SIZES if 0.75 <= size / source_size <= 1.34),
        key=lambda size: (abs(size - source_size), size),
    )
    return tuple(nearby[:MAX_WINDOW_LANES])


def eligible_window_sizes(feature, options):
    sizes = candidate_window_sizes(feature)
    threshold = options.min_volume_spike_ratio
    if threshold is None: return sizes  # fmt: skip # noqa: E701
    # A nonnegative peak cannot exceed the sum. Even a subnormal average
    # rounded down to a positive binary64 retains at least half its value.
    # A rounded zero average has a spike ratio of zero.
    return tuple(n for n in sizes if threshold <= 2 * n)


def retrieval_targets(
    query_feature: WindowFeature,
    intervals: tuple[CandleInterval, ...],
    options: SearchOptions,
) -> RetrievalTargets:
    sizes = eligible_window_sizes(query_feature, options)
    if options.start_time_from is None or options.end_time_to is None: return tuple((n, intervals) for n in sizes)  # fmt: skip # noqa: E701
    span = options.end_time_to - options.start_time_from
    targets = []
    for n in sizes:
        # The final candle must close strictly after its own opening time.
        allowed = tuple(
            iv for iv in intervals if (n - 1) * interval_duration(iv) < span
        )
        if allowed: targets.append((n, allowed))  # fmt: skip # noqa: E701
    return tuple(targets)


def resampled_query(query_feature: WindowFeature, window_size: int) -> WindowFeature:
    columns = [
        resample_series(
            list(query_feature.vector[channel::PER_CANDLE_FEATURE_COUNT]),
            window_size,
        )
        for channel in range(PER_CANDLE_FEATURE_COUNT)
    ]
    return WindowFeature(
        window_size=window_size,
        dimension=window_size * PER_CANDLE_FEATURE_COUNT,
        feature_version=query_feature.feature_version,
        vector=[
            value
            for index in range(window_size)
            for value in (column[index] for column in columns)
        ],
    )


def shifted_price_vectors(query: WindowFeature) -> Iterator[tuple[float, ...]]:
    """Approximate the two indexed starts half a stride away from the drawn chart."""
    prices = tuple(query.vector[::PER_CANDLE_FEATURE_COUNT])
    radius = WINDOW_STRIDES[query.window_size] // 2
    seen = {prices}
    for values in (
        [prices[0]] * radius + list(prices[:-radius]),
        list(prices[radius:]) + [prices[-1]] * radius,
    ):
        shifted = tuple(normalize_price_levels(values))
        if shifted in seen: continue  # fmt: skip # noqa: E701
        seen.add(shifted)
        yield shifted


def lane_row_budget(pool_size: int, lane_count: int) -> int:
    return ceil(RETRIEVAL_OVERFETCH * pool_size / lane_count)


def price_distance(query: WindowFeature, candidate: WindowFeature) -> float:
    expected = resample_series(list(query.vector[::4]), candidate.window_size)
    actual = candidate.vector[::4]
    return sqrt(
        sum((left - right) ** 2 for left, right in zip(expected, actual, strict=True))
        / len(actual)
    )


def candle_metadata(candles: Sequence[Candle]) -> dict[str, float | None]:
    quotes = [
        float(candle.quote_volume)
        for candle in candles
        if candle.quote_volume is not None
    ]
    metadata: dict[str, float | None] = {
        "price_change_pct": candles[-1].close / candles[0].close - 1,
        "volatility": pstdev(
            [
                log(right.close / left.close)
                for left, right in zip(candles, candles[1:], strict=False)
            ]
        )
        if len(candles) > 1
        else 0.0,
        "avg_quote_volume": None,
        "max_quote_volume": None,
        "total_quote_volume": None,
        "volume_spike_ratio": None,
        "volume_trend_slope": None,
    }
    if len(quotes) == len(candles):
        avg = mean(quotes)
        metadata.update(
            avg_quote_volume=avg,
            max_quote_volume=max(quotes),
            total_quote_volume=sum(quotes),
            volume_spike_ratio=max(quotes) / avg if avg > 0 else 0.0,
            volume_trend_slope=linear_slope([value / avg for value in quotes])
            if avg > 0
            else 0.0,
        )
    return metadata


def refined_candidates(
    seed: CandidateSegment,
    halo: list[Candle],
    query_feature: WindowFeature,
    options: SearchOptions,
) -> list[CandidateSegment]:
    """Retain the seed plus its best valid nearby start; never bridge missing bars."""
    step = interval_duration(seed.interval)
    radius = WINDOW_STRIDES[seed.window_size] // 2
    expected = resample_series(list(query_feature.vector[::4]), seed.window_size)
    # An off-grid candle does not replace a native open. Keep the same identity
    # as timestamp lookup, even when a caller supplies unordered or duplicate rows.
    by_time = {
        c.open_time: c for c in halo if not (c.open_time - seed.start_time) % step
    }
    halo = [by_time[t] for t in sorted(by_time)]
    log_closes = [log(c.close) for c in halo]
    nearby = []
    run_start = 0
    for end, candle in enumerate(halo, start=1):
        if end > 1 and candle.open_time - halo[end - 2].open_time != step: run_start = end - 1  # fmt: skip # noqa: E701
        start = end - seed.window_size
        if start < run_start: continue  # fmt: skip # noqa: E701
        offset, remainder = divmod(halo[start].open_time - seed.start_time, step)
        if remainder or abs(offset) > radius: continue  # fmt: skip # noqa: E701
        levels = normalize_price_levels(log_closes[start:end])
        distance = sqrt(
            sum((a - b) ** 2 for a, b in zip(expected, levels, strict=True))
            / len(levels)
        )
        nearby.append((distance, abs(offset), offset, start))

    # Check filters on the seed and nearest starts in turn. Expensive metadata is
    # needed only until both the eligible seed and best eligible shift are known.
    selected = []
    neighborhood = CandidateNeighborhood(tuple(halo), options)
    for distance, _, offset, start in sorted(nearby):
        if selected and offset != 0: continue  # fmt: skip # noqa: E701
        candidate = _candidate_at(
            seed,
            halo[start : start + seed.window_size],
            query_feature,
            distance,
            neighborhood,
        )
        if not passes_candidate_filters(candidate, options): continue  # fmt: skip # noqa: E701
        if offset == 0: return [candidate, *selected]  # fmt: skip # noqa: E701
        selected.append(candidate)
    return selected


def _candidate_at(
    seed: CandidateSegment,
    candles: Sequence[Candle],
    query: WindowFeature,
    distance: float,
    neighborhood: CandidateNeighborhood | None,
) -> CandidateSegment:
    start = candles[0].open_time
    return replace(
        seed,
        candidate_id=f"{seed.listing.listing_id}:{seed.interval.value}:{start.isoformat()}:{seed.window_size}:{query.feature_version}",
        start_time=start,
        end_time=candles[-1].close_time,
        candles=candles,
        vector_distance=distance,
        persisted_feature=seed.persisted_feature
        if start == seed.start_time
        else build_candle_window_feature(candles, seed.window_size),
        neighborhood=neighborhood,
        **candle_metadata(candles),
    )


def remaining_starts(
    candidate: CandidateSegment,
    query: WindowFeature,
    seen: set[tuple[str, CandleInterval, int, datetime]],
) -> Iterator[CandidateSegment]:
    """Scoreable windows within half a stride of this first-pass result."""
    neighborhood = candidate.neighborhood
    if neighborhood is None: return  # fmt: skip # noqa: E701
    halo = neighborhood.candles
    size = candidate.window_size
    step = interval_duration(candidate.interval)
    expected = resample_series(list(query.vector[::4]), size)
    for i in range(len(halo) - size + 1):
        first, last = halo[i], halo[i + size - 1]
        if abs(first.open_time - candidate.start_time) > (WINDOW_STRIDES[size] // 2) * step: continue  # fmt: skip # noqa: E701
        key = (candidate.listing.listing_id, candidate.interval, size, first.open_time)
        if key in seen or last.open_time - first.open_time != (size-1)*step: continue  # fmt: skip # noqa: E701
        bars = halo[i : i + size]
        if any(c.open_time != first.open_time + j*step for j,c in enumerate(bars)): continue  # fmt: skip # noqa: E701
        seen.add(key)
        levels = normalize_price_levels([log(c.close) for c in bars])
        distance = sqrt(
            sum((a - b) ** 2 for a, b in zip(expected, levels, strict=True)) / size
        )
        result = _candidate_at(candidate, bars, query, distance, None)
        if passes_candidate_filters(result,neighborhood.options): yield result  # fmt: skip # noqa: E701


def select_refined_pool(
    candidates: list[CandidateSegment], limit: int
) -> list[CandidateSegment]:
    """Reserve half the budget for lane order and rank remaining starts by price RMS."""
    if len(candidates) <= limit: return candidates  # fmt: skip # noqa: E701
    protected = limit // 2
    remaining = sorted(candidates[protected:], key=lambda item: item.vector_distance)
    return candidates[:protected] + remaining[: limit - protected]


def select_indexed_candidates(
    primary: list[CandidateSegment],
    shifted: list[CandidateSegment],
    options: SearchOptions,
) -> list[CandidateSegment]:
    """Use full reranking for the already refined starts that fit the work budget."""
    candidates = primary + shifted
    if (
        len(candidates) <= MAX_NATIVE_WINDOWS
        and sum(c.window_size for c in candidates) <= MAX_NATIVE_SAMPLES
    ):
        return candidates

    # Retain the primary lane/rms allocation and shifted reserve on broad requests.
    reserved = select_refined_pool(primary, options.candidate_pool_size)
    shifted_reserve = sorted(shifted, key=lambda c: c.vector_distance)[: options.top_k]
    selected = []
    seen = set()
    remaining_samples = MAX_NATIVE_SAMPLES
    for candidate in chain(
        reserved, shifted_reserve, sorted(candidates, key=lambda c: c.vector_distance)
    ):
        if len(selected) >= MAX_NATIVE_WINDOWS: break  # fmt: skip # noqa: E701
        if candidate.candidate_id in seen or candidate.window_size > remaining_samples: continue  # fmt: skip # noqa: E701
        seen.add(candidate.candidate_id)
        selected.append(candidate)
        remaining_samples -= candidate.window_size
    return selected
