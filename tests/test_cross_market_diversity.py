from dataclasses import replace
from datetime import timedelta

import pytest

from app.application.bootstrap import build_analysis_service
from app.application.source_exclusion import exclude_source_window
from app.candle_features.encoding import build_candle_window_feature
from app.contracts.search import AnalysisSearchRequest, SearchResultsRequest
from app.market_data.listings import candidate_listing_from_market
from app.market_data.shape_identity import shape_symbol, shape_symbol_aliases
from app.shared.enums import CandleInterval, QuerySourceType
from app.similarity_search.adapters.memory_candidates import build_fixture_candidate
from app.similarity_search.candidate_policy import passes_candidate_filters
from app.similarity_search.diversity import select_diverse_results
from app.similarity_search.models import QueryWindowExclusion, SearchOptions
from app.similarity_search.ranking_models import RankedCandidate, SimilarityScores
from app.similarity_search.retrieval_policy import (
    refined_candidates,
    select_refined_pool,
)


def _result(
    symbol,
    market,
    score,
    *,
    offset=0,
    size=96,
    exchange="BINANCE",
    interval=CandleInterval.ONE_DAY,
):
    seed = build_fixture_candidate("same-event", symbol, interval, size, 0.9, 0.7)
    delta = timedelta(days=offset)
    candles = tuple(
        replace(c, open_time=c.open_time + delta, close_time=c.close_time + delta)
        for c in seed.candles
    )
    candidate = replace(
        seed,
        candidate_id=f"{market}:{symbol}:{offset}",
        listing=candidate_listing_from_market(
            symbol=symbol, exchange=exchange, market_type=market
        ),
        start_time=candles[0].open_time,
        end_time=candles[-1].close_time,
        candles=candles,
    )
    return RankedCandidate(
        candidate,
        99,
        1 - score,
        score,
        SimilarityScores(score, score, score, score, score, score),
        QuerySourceType.DB_OHLCV,
    )


@pytest.mark.parametrize("winner", ["SPOT", "USD_M_FUTURES"])
def test_gala_shifted_spot_future_keeps_higher_score_regardless_of_input_order(winner):
    spot = _result("GALAUSDT", "SPOT", 0.9 if winner == "SPOT" else 0.8)
    perp = _result(
        "GALAUSDT", "USD_M_FUTURES", 0.9 if winner != "SPOT" else 0.8, offset=5
    )
    for items in ([spot, perp], [perp, spot]):
        selected = select_diverse_results(items, 20)
        assert len(selected) == 1
        assert selected[0].candidate.market_type == winner
        assert selected[0].rank == 1


@pytest.mark.parametrize(
    "symbol,sibling",
    [
        ("BONKUSDT", "1000BONKUSDT"),
        ("FLOKIUSDT", "1000FLOKIUSDT"),
        ("LUNCUSDT", "1000LUNCUSDT"),
        ("PEPEUSDT", "1000PEPEUSDT"),
        ("SHIBUSDT", "1000SHIBUSDT"),
        ("XECUSDT", "1000XECUSDT"),
    ],
)
def test_verified_multiplier_siblings_are_collapsed(symbol, sibling):
    assert (
        len(
            select_diverse_results(
                [_result(symbol, "SPOT", 0.8), _result(sibling, "USD_M_FUTURES", 0.9)],
                20,
            )
        )
        == 1
    )
    spot = _result(symbol, "SPOT", 0.8).candidate
    perp = _result(sibling, "USD_M_FUTURES", 0.9).candidate
    for source, other in ((spot, perp), (perp, spot)):
        exclusion = QueryWindowExclusion(
            source.symbol,
            "BINANCE",
            source.market_type,
            source.interval,
            source.start_time,
            source.end_time,
        )
        assert not passes_candidate_filters(
            other, SearchOptions(query_window_exclusion=exclusion)
        )
        assert set(shape_symbol_aliases(source.symbol, "BINANCE")) == {symbol, sibling}
    assert shape_symbol(sibling, "BYBIT") == sibling
    assert shape_symbol("1000SOMETHINGUSDT", "BINANCE") == "1000SOMETHINGUSDT"


def test_separate_events_assets_exchanges_and_intervals_are_preserved():
    first = _result("GALAUSDT", "SPOT", 0.9)
    for other in (
        _result("GALAUSDT", "USD_M_FUTURES", 0.8, offset=60),
        _result("GALAUSDT", "USD_M_FUTURES", 0.8, offset=48),
        _result("OTHERUSDT", "SPOT", 0.8),
        _result("GALAUSDT", "SPOT", 0.8, exchange="BYBIT"),
        _result("GALAUSDT", "SPOT", 0.8, interval=CandleInterval.ONE_HOUR),
    ):
        assert len(select_diverse_results([first, other], 20)) == 2
    assert select_diverse_results([first], 0) == []


@pytest.mark.parametrize("source", list(QuerySourceType))
def test_source_exclusion_uses_known_range_even_with_image_tail_or_fallback(source):
    service = build_analysis_service()
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "source",
            "search_pipeline_version": "v2",
            "search_options": {"search_profile": "fixed_window", "top_k": 10},
            "symbol": "BTCUSDT",
            "interval": "1h",
            "date_range": {
                "start_time": "2024-01-01T00:00:00Z",
                "end_time": "2024-01-03T00:00:00Z",
            },
        }
    )
    checkpoint = service.extract_input_pattern(request)
    context = checkpoint.search_context.model_copy(update={"query_source": source})
    assert (
        exclude_source_window(SearchOptions(), context).query_window_exclusion
        is not None
    )
    unknown_market = context.model_copy(update={"market_type": None})
    assert (
        exclude_source_window(SearchOptions(), unknown_market).query_window_exclusion
        is not None
    )
    missing = context.model_copy(update={"range_end": None})
    assert (
        exclude_source_window(SearchOptions(), missing).query_window_exclusion is None
    )
    legacy = context.model_copy(update={"search_pipeline_version": "v1"})
    assert exclude_source_window(SearchOptions(), legacy).query_window_exclusion is None


def test_integrated_and_progressive_requests_pass_exclusion_to_repository():
    class SpyRepository:
        def __init__(self):
            self.calls = []

        def search(self, query_feature, interval, options):
            self.calls.append(options)
            return []

    spy = SpyRepository()
    service = build_analysis_service(v2_candidate_search=spy)
    request = AnalysisSearchRequest.model_validate(
        {
            "request_id": "exclusion",
            "search_pipeline_version": "v2",
            "search_options": {"search_profile": "fixed_window", "top_k": 10},
            "symbol": "BTCUSDT",
            "interval": "1d",
            "date_range": {
                "start_time": "2024-01-01T00:00:00Z",
                "end_time": "2024-01-03T00:00:00Z",
            },
        }
    )
    service.search(request)
    checkpoint = service.extract_input_pattern(request)
    service.search_results(
        SearchResultsRequest(
            request_id=request.request_id,
            search_pipeline_version="v2",
            input_pattern=checkpoint.input_pattern,
            search_context=checkpoint.search_context,
            search_options=checkpoint.effective_search_options,
        )
    )
    assert len(spy.calls) == 2
    for options in spy.calls:
        assert options.query_window_exclusion is not None
        assert options.query_window_exclusion.symbol == "BTCUSDT"


def test_refinement_rebuilds_persisted_feature_and_rechecks_source_exclusion():
    result = _result("GUAUSDT", "USD_M_FUTURES", 0.9, size=12)
    seed = result.candidate
    feature = build_candle_window_feature(seed.candles, 12)
    seed = replace(seed, persisted_feature=feature)
    refined = refined_candidates(seed, list(seed.candles), feature, SearchOptions())
    assert len(refined) == 1
    assert refined[0].persisted_feature == feature
    exclusion = QueryWindowExclusion(
        seed.symbol,
        seed.listing.exchange,
        seed.market_type,
        seed.interval,
        seed.start_time,
        seed.end_time,
    )
    assert (
        refined_candidates(
            seed,
            list(seed.candles),
            feature,
            SearchOptions(query_window_exclusion=exclusion),
        )
        == []
    )


def test_refined_shift_has_its_own_feature_instead_of_stale_seed_vector():
    full = _result("GUAUSDT", "USD_M_FUTURES", 0.9, size=24).candidate.candles
    seed_candles = full[3:15]
    seed = replace(
        _result("GUAUSDT", "USD_M_FUTURES", 0.9, size=12).candidate,
        start_time=seed_candles[0].open_time,
        end_time=seed_candles[-1].close_time,
        candles=seed_candles,
        persisted_feature=build_candle_window_feature(seed_candles, 12),
    )
    query = build_candle_window_feature(full[4:16], 12)
    results = refined_candidates(seed, list(full), query, SearchOptions())
    off_grid = replace(full[6], open_time=full[6].open_time + timedelta(seconds=1))
    scrambled = [*reversed(full), off_grid, full[4]]
    assert refined_candidates(seed, scrambled, query, SearchOptions()) == results
    shifted = [item for item in results if item.start_time != seed.start_time]
    assert shifted
    for item in shifted:
        assert item.persisted_feature == build_candle_window_feature(item.candles, 12)
        assert item.persisted_feature != seed.persisted_feature


def test_full_score_can_recover_a_start_beyond_the_first_half_stride():
    from app.similarity_search.ranking import RankingService
    from app.similarity_search.ranking_models import RankingWeights
    from app.similarity_search.ranking_v2 import V2RankingStrategy

    full = _result("SOLUSDT", "USD_M_FUTURES", 0.9, size=24).candidate.candles
    seed = _result("SOLUSDT", "USD_M_FUTURES", 0.9, size=12).candidate
    seed = replace(
        seed,
        start_time=full[4].open_time,
        end_time=full[15].close_time,
        candles=full[4:16],
    )
    target = full[7:19]
    feature = build_candle_window_feature(target)
    first = refined_candidates(
        seed, list(full), feature, SearchOptions(end_time_to=target[-1].close_time)
    )
    assert all(c.start_time != target[0].open_time for c in first)
    ranked = RankingService(V2RankingStrategy()).rerank(
        list(target), first, RankingWeights(), query_feature=feature
    )
    assert ranked[0].candidate.start_time == target[0].open_time
    assert ranked[0].score == pytest.approx(1)
    assert len({r.candidate.start_time for r in ranked}) == len(ranked)
    assert all(r.candidate.end_time <= target[-1].close_time for r in ranked)


def test_refined_pool_keeps_leading_lane_results_and_admits_later_closer_starts():
    seed = _result("BTCUSDT", "SPOT", 0.9, size=12).candidate
    candidates = [
        replace(seed, candidate_id=str(i), vector_distance=distance)
        for i, distance in enumerate([0.7, 0.6, 0.5, 0.4, 0.1, 0.1, 0.2])
    ]
    assert [item.candidate_id for item in select_refined_pool(candidates, 4)] == [
        "0",
        "1",
        "4",
        "5",
    ]
    assert select_refined_pool(candidates, 8) == candidates


def test_indexed_reranking_budgets_preserve_reserves_and_fill_with_windows_that_fit(
    monkeypatch,
):
    from app.similarity_search import retrieval_policy as policy

    seed = _result("BTCUSDT", "SPOT", 0.9, size=12).candidate
    primary = [
        replace(seed, candidate_id=str(i), vector_distance=i / 1000) for i in range(101)
    ]
    shifted = [
        replace(seed, candidate_id=f"s{i}", vector_distance=i / 1000) for i in range(12)
    ]
    shifted[10] = replace(
        _result("BTCUSDT", "SPOT", 0.9, size=24).candidate,
        candidate_id="s10",
        vector_distance=0.01,
    )
    options = SearchOptions(top_k=10, candidate_pool_size=100)
    reserved = primary[:100] + shifted[:10]
    monkeypatch.setattr(policy, "MAX_NATIVE_SAMPLES", 111 * 12)
    assert policy.select_indexed_candidates(primary, shifted, options) == reserved + [
        shifted[11]
    ]
    monkeypatch.setattr(policy, "MAX_NATIVE_SAMPLES", 125 * 12)
    monkeypatch.setattr(policy, "MAX_NATIVE_WINDOWS", 110)
    assert policy.select_indexed_candidates(primary, shifted, options) == reserved
    monkeypatch.setattr(policy, "MAX_NATIVE_WINDOWS", 113)
    assert (
        policy.select_indexed_candidates(primary, shifted, options) == primary + shifted
    )
