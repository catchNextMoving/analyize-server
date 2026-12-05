from dataclasses import replace
from datetime import timedelta
from math import inf, nextafter

import pytest

from app.application.bootstrap import build_analysis_service
from app.candle_features.encoding import build_candle_window_feature
from app.contracts.search import AnalysisSearchRequest
from app.market_data.adapters.memory_symbols import InMemoryMarketSymbolRepository
from app.market_data.models import MarketSymbol
from app.shared.enums import CandleInterval, QuerySourceType
from app.similarity_search.adapters import postgres_channel_windows as channels
from app.similarity_search.adapters.memory_candidates import build_fixture_candidate
from app.similarity_search.candidate_policy import (
    passes_candidate_filters,
    passes_window_volume_filters,
)
from app.similarity_search.diversity import select_diverse_results
from app.similarity_search.execution import _single_channel_pattern
from app.similarity_search.models import SearchOptions
from app.similarity_search.ranking_models import RankingWeights
from app.similarity_search.ranking_v2 import V2RankingStrategy


@pytest.mark.parametrize(
    ("compact", "sizes"), [(False, [1, 1, 1, 1, 1]), (True, [4, 1])]
)
def test_history_batches_preserve_order_and_bound_each_read(compact, sizes):
    rows = [{"bar_count": 16_384, "position": n} for n in range(5)]
    batches = list(channels._history_batches(iter(rows), compact=compact))
    assert [len(batch) for batch in batches] == sizes
    assert [row for batch in batches for row in batch] == rows


@pytest.mark.parametrize("channel", ["wick", "volume_pattern"])
def test_native_screen_matches_full_scores_at_every_contiguous_start(channel):
    seed = build_fixture_candidate(
        "screen", "ETHUSDT", CandleInterval.ONE_DAY, 48, 0.4, 0.6
    )
    bars = list(seed.candles)
    bars[11] = replace(bars[11], quote_volume=None)
    del bars[25]
    source = list(seed.candles[15:39])
    query = build_candle_window_feature(source, 24)
    weights = RankingWeights(
        0, 0, float(channel == "wick"), float(channel == "volume_pattern"), 0
    )
    pattern = _single_channel_pattern(
        weights, query, QuerySourceType.DB_OHLCV, lambda: source
    )
    strategy = V2RankingStrategy()
    step = timedelta(days=1)
    for size in (12, 24):
        columns = channels._channel_columns(bars, pattern)
        distances = tuple(
            channels.prepare_channel_rms(q, size) for q in pattern.columns
        )
        scores = dict(
            channels._window_scores(
                bars, columns, size, step, distances, pattern.turnover_cdf
            )
        )
        for i in range(len(bars) - size + 1):
            window = bars[i : i + size]
            if window[-1].open_time - window[0].open_time != (size - 1) * step:
                assert i not in scores
                continue
            candidate = replace(
                seed,
                candles=window,
                window_size=size,
                start_time=window[0].open_time,
                end_time=window[-1].close_time,
                persisted_feature=None,
            )
            assert (
                round(scores[i], 6)
                == strategy.score(
                    source, candidate, weights, QuerySourceType.DB_OHLCV, query
                ).score
            )


@pytest.mark.parametrize("channel", ["volume_pattern", "wick"])
def test_indexed_neighborhoods_match_brute_force_with_overlapping_seeds_and_markets(
    channel,
):
    seeds = [
        build_fixture_candidate("seed", symbol, CandleInterval.ONE_DAY, 48, drift, 0.7)
        for symbol, drift in (("ETHUSDT", 0.2), ("ADAUSDT", 0.8), ("ETHUSDT", 1.2))
    ]
    source = list(seeds[2].candles[11:23])
    feature = build_candle_window_feature(source, 12)
    weights = RankingWeights(
        0, 0, float(channel == "wick"), float(channel == "volume_pattern"), 0
    )
    pattern = _single_channel_pattern(
        weights, feature, QuerySourceType.DB_OHLCV, lambda: source
    )
    options = SearchOptions(
        top_k=10,
        candidate_pool_size=100,
        channel_pattern=pattern,
        start_time_from=seeds[0].candles[2].open_time,
        end_time_to=seeds[0].candles[-3].close_time,
    )
    rows, halos, reference = [], [], []
    for index, seed in enumerate(seeds):
        market = "USD_M_FUTURES" if index == 2 else "SPOT"
        row = dict(
            market_symbol_id=index + 1,
            exchange="BINANCE",
            asset_class="crypto",
            market_type=market,
            symbol=seed.symbol,
            interval_code="1d",
            window_size=12,
        )
        bars = list(seed.candles)
        rows.extend((row, row))
        halos.extend((bars[:34], bars[19:]))
        for start in range(len(bars) - 11):
            window = bars[start : start + 12]
            data = dict(
                row,
                window_start_time=window[0].open_time,
                window_end_time=window[-1].close_time,
                vector_distance=0,
            )
            candidate = channels._row_to_candidate(
                data, window, feature=build_candle_window_feature(window, 12)
            )
            if passes_candidate_filters(candidate, options):
                reference.append(
                    V2RankingStrategy().score(
                        source, candidate, weights, QuerySourceType.DB_OHLCV, feature
                    )
                )
    expected = [r.candidate.candidate_id for r in select_diverse_results(reference, 10)]
    actual = channels.indexed_channel_windows(rows, halos, options, feature)
    assert [c.candidate_id for c in actual] == expected


def test_volume_filter_rejections_do_not_spend_window_materialization_budget(
    monkeypatch,
):
    seed = build_fixture_candidate(
        "budget", "ETHUSDT", CandleInterval.ONE_DAY, 48, 0.4, 0.6
    )
    bars = [
        replace(bar, quote_volume=10.0 if index >= 24 else 0.0)
        for index, bar in enumerate(seed.candles)
    ]
    query = build_candle_window_feature(bars[:24], 24)
    pattern = _single_channel_pattern(
        RankingWeights(0, 0, 1, 0, 0),
        query,
        QuerySourceType.DB_OHLCV,
        lambda: bars[:24],
    )
    options = SearchOptions(channel_pattern=pattern, min_avg_quote_volume=10.0)
    row = dict(
        market_symbol_id=1,
        exchange="BINANCE",
        symbol="ETHUSDT",
        market_type="SPOT",
        asset_class="crypto",
        interval_code="1d",
        window_size=24,
    )
    monkeypatch.setattr(channels, "MAX_NATIVE_WINDOWS", 1)
    found = channels.indexed_channel_windows([row], [bars], options, query)
    assert [candidate.start_time for candidate in found] == [bars[24].open_time]


@pytest.mark.parametrize(
    "quotes", [[0.0] * 24, [None] + [1.0] * 23, [1e18] + [3.5] * 23]
)
def test_early_volume_filter_preserves_metadata_threshold_boundaries(quotes):
    seed = build_fixture_candidate(
        "threshold", "ETHUSDT", CandleInterval.ONE_DAY, 24, 0.4, 0.6
    )
    bars = [
        replace(bar, quote_volume=q)
        for bar, q in zip(seed.candles, quotes, strict=True)
    ]
    candidate = replace(seed, candles=bars, **channels.candle_metadata(bars))
    for attr in (
        "avg_quote_volume",
        "max_quote_volume",
        "total_quote_volume",
        "volume_spike_ratio",
    ):
        value = getattr(candidate, attr)
        thresholds = (
            [0.0]
            if value is None
            else [value, nextafter(value, inf), max(0.0, nextafter(value, -inf))]
        )
        for threshold in thresholds:
            options = SearchOptions(**{"min_" + attr: threshold})
            assert passes_window_volume_filters(
                quotes, options
            ) == passes_candidate_filters(candidate, options)


def test_indexed_radius_preserves_both_work_bounds(monkeypatch):
    seed = build_fixture_candidate(
        "radius", "BTCUSDT", CandleInterval.ONE_HOUR, 48, 0.4, 0.5
    )
    query = build_candle_window_feature(seed.candles, 48)
    pattern = _single_channel_pattern(
        RankingWeights(0, 0, 1, 0, 0), query, QuerySourceType.DB_OHLCV, lambda: []
    )
    rows = [dict(window_size=48), dict(window_size=72)]
    monkeypatch.setattr(channels, "MAX_GROUP_BARS", 200)
    monkeypatch.setattr(channels, "MAX_HALO_SAMPLES", 6_000)
    assert channels.indexed_channel_radius(rows, pattern) == 12
    monkeypatch.setattr(channels, "MAX_HALO_SAMPLES", 5_999)
    assert channels.indexed_channel_radius(rows, pattern) is None
    monkeypatch.setattr(channels, "MAX_HALO_SAMPLES", 10_000)
    assert channels.indexed_channel_radius(rows, pattern) == 20
    assert channels.indexed_channel_radius(rows, None) is None


def test_native_channel_scope_bounds_work_before_reading_candle_payloads(monkeypatch):
    seed = build_fixture_candidate(
        "scope", "ETHUSDT", CandleInterval.ONE_DAY, 24, 0.4, 0.6
    )
    feature = build_candle_window_feature(seed.candles, 24)
    pattern = _single_channel_pattern(
        RankingWeights(0, 0, 1, 0, 0),
        feature,
        QuerySourceType.IMAGE_EXTRACTED,
        lambda: pytest.fail("image wick does not load candles"),
    )
    options = SearchOptions(channel_pattern=pattern)
    row = dict(
        market_symbol_id=1,
        exchange="BINANCE",
        symbol="ETHUSDT",
        market_type="SPOT",
        first_open=seed.candles[0].open_time,
        last_open=seed.candles[-1].open_time,
    )
    monkeypatch.setattr(channels, "history_ranges", lambda *_: [row])
    targets = ((24, (CandleInterval.ONE_DAY,)),)
    monkeypatch.setattr(channels, "MAX_CHANNEL_SAMPLES", 48)
    scope = channels.channel_scope(None, targets, options)
    assert len(scope.requests) == 1 and not scope.projected
    monkeypatch.setattr(channels, "MAX_CHANNEL_SAMPLES", 47)
    assert channels.channel_scope(None, targets, options).projected
    assert channels.channel_scope(
        None, targets, replace(options, min_avg_quote_volume=0.0)
    ).projected
    monkeypatch.setattr(channels, "MAX_PROJECTED_WICK_SAMPLES", 47)
    assert channels.channel_scope(None, targets, options) is None
    monkeypatch.setattr(channels, "MAX_CHANNEL_SAMPLES", 48_000)
    monkeypatch.setattr(channels, "MAX_GROUP_BARS", 47)
    monkeypatch.setattr(
        channels,
        "history_ranges",
        lambda *_: [
            dict(row, asset_class="crypto"),
            dict(
                row,
                asset_class="crypto",
                market_symbol_id=2,
                market_type="USD_M_FUTURES",
            ),
        ],
    )
    monkeypatch.setattr(channels, "MAX_PROJECTED_WICK_SAMPLES", 96_000)
    assert channels.channel_scope(None, targets, options).projected
    monkeypatch.setattr(channels, "MAX_PROJECTED_BYTES", 48 * 40 - 1)
    assert channels.channel_scope(None, targets, options) is None
    assert (
        channels.channel_scope(None, targets, replace(options, channel_pattern=None))
        is None
    )
    assert (
        _single_channel_pattern(
            RankingWeights(0, 0, 0, 1, 0),
            feature,
            QuerySourceType.IMAGE_EXTRACTED,
            lambda: pytest.fail("image has no quote volume"),
        )
        is None
    )


@pytest.mark.parametrize(
    ("instrument", "product", "markets", "expected"),
    [
        ("perpetual_future", "derivative", ["SPOT", "USD_M_FUTURES"], "USD_M_FUTURES"),
        ("spot_pair", "cash", ["USD_M_FUTURES"], "SPOT"),
        ("perpetual_future", "derivative", ["SPOT"], "USD_M_FUTURES"),
        ("spot_pair", "cash", ["USD_M_FUTURES", "SPOT"], "SPOT"),
    ],
)
@pytest.mark.parametrize(
    "identity", [{}, {"assetClass": "crypto", "exchange": "BINANCE"}]
)
def test_checkpoint_source_market_is_independent_of_candidate_markets(
    instrument, product, markets, expected, identity
):
    repository = InMemoryMarketSymbolRepository(
        [
            MarketSymbol("ETHUSDT", market_type=m, exchange="BINANCE", status="TRADING")
            for m in ("SPOT", "USD_M_FUTURES")
        ]
    )
    service = build_analysis_service(market_symbol_repository=repository)
    request = AnalysisSearchRequest.model_validate(
        dict(
            request_id="source-market",
            search_pipeline_version="v2",
            symbol="ETHUSDT",
            interval="1d",
            date_range=dict(
                start_time="2024-01-01T00:00:00Z", end_time="2024-01-25T00:00:00Z"
            ),
            sourceChart=dict(
                **identity,
                instrumentType=instrument,
                productForm=product,
            ),
            search_options=dict(
                search_profile="fixed_window", filters=dict(market_types=markets)
            ),
        )
    )
    checkpoint = service.extract_input_pattern(request)
    assert checkpoint.search_context.market_type == expected
    assert set(checkpoint.effective_search_options.filters.market_types) == set(markets)
