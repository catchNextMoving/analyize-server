from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from app.candle_features.encoding import build_candle_window_feature
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.memory import InMemoryCandidateSearchRepository
from app.similarity_search.adapters.memory_candidates import build_fixture_candidate
from app.similarity_search.adapters.memory_v2 import InMemoryV2CandidateSearchRepository
from app.similarity_search.adapters.postgres_v2_query import _v2_sidecar_query
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.models import QueryWindowExclusion, SearchOptions


def _candidate(symbol="BTCUSDT", interval=CandleInterval.ONE_HOUR):
    return build_fixture_candidate("fixture-query", symbol, interval, 12, 0.9, 0.7)


def _exclusion(candidate, **overrides):
    return QueryWindowExclusion(
        **{
            "symbol": candidate.symbol,
            "exchange": candidate.listing.exchange,
            "market_type": candidate.market_type,
            "interval": candidate.interval,
            "start_time": candidate.start_time,
            "end_time": candidate.end_time,
            **overrides,
        }
    )


def test_overlapping_same_market_query_is_excluded_after_normalization():
    candidate = _candidate()
    exclusion = _exclusion(
        candidate,
        symbol=" btcusdt ",
        exchange=" binance ",
        market_type=" usd_m_futures ",
    )
    assert exclusion.symbol == "BTCUSDT"
    assert not passes_candidate_filters(
        candidate, SearchOptions(query_window_exclusion=exclusion)
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"symbol": "ETHUSDT"},
        {"exchange": "BYBIT"},
        {"interval": CandleInterval.FOUR_HOURS},
    ],
)
def test_other_identity_or_interval_is_not_excluded(overrides):
    candidate = _candidate()
    assert passes_candidate_filters(
        candidate,
        SearchOptions(query_window_exclusion=_exclusion(candidate, **overrides)),
    )


@pytest.mark.parametrize(
    "query_market,candidate_market",
    [("USD_M_FUTURES", "SPOT"), ("SPOT", "USD_M_FUTURES")],
)
def test_overlapping_spot_futures_sibling_is_excluded(query_market, candidate_market):
    candidate = _candidate("SYNUSDT", CandleInterval.FOUR_HOURS)
    candidate = replace(
        candidate, listing=replace(candidate.listing, market_type=candidate_market)
    )
    options = SearchOptions(
        query_window_exclusion=_exclusion(candidate, market_type=query_market)
    )
    assert not passes_candidate_filters(candidate, options)
    assert passes_candidate_filters(
        candidate,
        replace(
            options,
            query_window_exclusion=_exclusion(
                candidate,
                market_type=query_market,
                start_time=candidate.end_time,
                end_time=candidate.end_time + timedelta(hours=4),
            ),
        ),
    )


def test_adjacent_windows_are_kept_and_partial_overlap_is_excluded():
    candidate = _candidate()
    for start, end in (
        (candidate.end_time, candidate.end_time + timedelta(hours=1)),
        (candidate.start_time - timedelta(hours=1), candidate.start_time),
    ):
        assert passes_candidate_filters(
            candidate,
            SearchOptions(
                query_window_exclusion=_exclusion(
                    candidate, start_time=start, end_time=end
                )
            ),
        )
    assert not passes_candidate_filters(
        candidate,
        SearchOptions(
            query_window_exclusion=_exclusion(
                candidate,
                start_time=candidate.end_time - timedelta(hours=1),
                end_time=candidate.end_time + timedelta(hours=1),
            )
        ),
    )


def test_exclusion_validation_rejects_incomplete_identity_or_invalid_time():
    candidate = _candidate()
    for invalid in (
        {"exchange": " "},
        {"start_time": datetime(2024, 1, 1)},
        {"end_time": candidate.start_time},
    ):
        with pytest.raises(ValueError):
            _exclusion(candidate, **invalid)


def test_sql_exclusion_is_applied_before_lane_limit():
    candidate = _candidate()
    exclusion = _exclusion(candidate)
    feature = build_candle_window_feature(candidate.candles, 12)
    query, params = _v2_sidecar_query(
        12,
        feature.vector[::4],
        CandleInterval.ONE_HOUR,
        SearchOptions(query_window_exclusion=exclusion),
        10,
        exact=False,
    )
    assert query.index(
        "price_feature.window_start_time < %s and price_feature.window_end_time > %s"
    ) < query.index("limit %s")
    assert params[-8:-3] == (
        [exclusion.symbol],
        exclusion.exchange,
        exclusion.interval.value,
        exclusion.end_time,
        exclusion.start_time,
    )


def test_memory_v2_excludes_query_but_v1_rollback_preserves_baseline():
    repository = InMemoryV2CandidateSearchRepository()
    feature = build_candle_window_feature(_candidate().candles, 12)
    options = SearchOptions()
    baseline = repository.search(feature, CandleInterval.ONE_HOUR, options)
    own = baseline[0]
    excluded_options = replace(options, query_window_exclusion=_exclusion(own))
    filtered = repository.search(feature, CandleInterval.ONE_HOUR, excluded_options)
    assert own.candidate_id not in {candidate.candidate_id for candidate in filtered}
    assert any(candidate.symbol != own.symbol for candidate in filtered)
    legacy = InMemoryCandidateSearchRepository()
    assert legacy.search(feature, CandleInterval.ONE_HOUR, options) == legacy.search(
        feature, CandleInterval.ONE_HOUR, excluded_options
    )


def test_source_market_type_is_not_required_to_exclude_same_pair_range():
    candidate = _candidate()
    assert not passes_candidate_filters(
        candidate,
        SearchOptions(query_window_exclusion=_exclusion(candidate, market_type=None)),
    )
