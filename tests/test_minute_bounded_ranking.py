from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import nextafter
from random import Random

import pytest

from app.candle_features.encoding import build_candle_window_feature
from app.market_data.models import Candle
from app.shared.enums import CandleInterval, QuerySourceType
from app.similarity_search.adapters import postgres_bounded_windows as exhaustive
from app.similarity_search.adapters import postgres_minute_bounds as bounded
from app.similarity_search.diversity import select_diverse_results
from app.similarity_search.execution import _retrieval_pattern
from app.similarity_search.models import (
    QueryWindowExclusion,
    RankingWeights,
    SearchOptions,
)
from app.similarity_search.ranking_v2 import V2RankingStrategy

START = datetime(2025, 1, 1, tzinfo=UTC)
STEP = timedelta(minutes=5)
INTERVAL = CandleInterval.FIVE_MINUTES


def _history(seed, *, flat, missing):
    rng = Random(seed)
    prices = [9.0]
    bars = []
    for i in range(68):
        a = prices[-1]
        b = (
            nextafter(a, rng.choice([0.0, 12.0]))
            if flat
            else a + rng.uniform(-0.25, 0.25)
        )
        prices.append(b)
        start = START + (i + (i >= 18)) * STEP
        quote = (
            None
            if missing and i in (5, 32)
            else (40.0 if flat else rng.uniform(20, 65))
        )
        bars.append(
            Candle(
                start,
                start + STEP - timedelta(milliseconds=1),
                a,
                max(a, b),
                min(a, b),
                b,
                quote_volume=quote,
            )
        )
    return bars


@pytest.mark.parametrize("flat", [False, True])
@pytest.mark.parametrize(
    "weights",
    [
        RankingWeights(0.65, 0.12, 0.08, 0.10, 0.05),
        RankingWeights(0, 0.4, 0.2, 0.2, 0.2),
        RankingWeights(1, 0, 0, 0, 0),
    ],
)
@pytest.mark.parametrize("alignment", [(0.0, 0.1), (0.1, 0.05), (0.25, 1e6)])
@pytest.mark.parametrize("threshold", [None, 45.0])
def test_lazy_selection_matches_every_filtered_native_start(
    monkeypatch, flat, weights, threshold, alignment
):
    histories = [_history(seed, flat=flat, missing=True) for seed in (19, 37, 63)]
    # Repeated bars force score and distance ties across two markets.
    histories.append(histories[2])
    listings = [
        dict(
            market_symbol_id=i,
            exchange="BINANCE",
            market_type=market,
            symbol=symbol,
            asset_class="crypto",
        )
        for i, (symbol, market) in enumerate(
            (
                ("BTCUSDT", "SPOT"),
                ("BTCUSDT", "USD_M_FUTURES"),
                ("ETHUSDT", "SPOT"),
                ("ETHUSDT", "USD_M_FUTURES"),
            )
        )
    ]

    def history(_db, requests): return (histories[r["market_symbol_id"]] for r in requests)  # fmt: skip

    monkeypatch.setattr(bounded, "_iter_completed_candidate_candles", history)
    monkeypatch.setattr(exhaustive, "_iter_completed_candidate_candles", history)
    source = _history(42, flat=flat, missing=False)[22:41]
    feat = build_candle_window_feature(source, 24)
    source_type = QuerySourceType.DB_OHLCV
    opts = SearchOptions(
        start_time_from=START,
        end_time_to=START + 68 * STEP + timedelta(seconds=3),
        min_avg_quote_volume=threshold,
        query_window_exclusion=QueryWindowExclusion(
            "BTCUSDT", "BINANCE", "SPOT", INTERVAL, START + 30 * STEP, START + 36 * STEP
        ),
        channel_pattern=_retrieval_pattern(weights, feat, source_type, lambda: source),
    )
    sizes = [(12, (INTERVAL,)), (24, (INTERVAL,)), (48, (INTERVAL,))]
    strategy = V2RankingStrategy(
        dtw_band_fraction=alignment[0], dtw_warp_penalty=alignment[1]
    )

    def score(candidate): return strategy.score(source, candidate, weights, source_type, feat)  # fmt: skip

    pool = bounded.minute_window_pool(None, listings, sizes, opts, feat, alignment)
    for series in pool.series:
        for start in series.starts:
            candidate = series.materialize(start)
            if candidate is not None: assert score(candidate).score <= series.bounds[start] + 1.01e-6  # fmt: skip # noqa: E701
    expected = [
        score(c) for c in exhaustive.native_windows(None, listings, sizes, opts, feat)
    ]
    assert pool.select(score, strategy.sort_key, 20) == select_diverse_results(
        expected, 20
    )


def test_unbounded_or_mixed_scope_never_issues_a_minute_catalog_query():
    source = _history(9, flat=False, missing=False)[:24]
    feature = build_candle_window_feature(source, 24)
    pattern = _retrieval_pattern(
        RankingWeights(), feature, QuerySourceType.DB_OHLCV, lambda: source
    )
    options = SearchOptions(channel_pattern=pattern)
    minute = [(24, (INTERVAL,))]
    assert bounded.minute_bound_listings(None, minute, options, feature) is None
    ranged = replace(
        options, start_time_from=START, end_time_to=START + timedelta(days=180)
    )
    assert bounded.minute_bound_listings(None, minute, ranged, feature) is None
    mixed = [(24, (INTERVAL, CandleInterval.ONE_HOUR))]
    assert (
        bounded.minute_bound_listings(
            None, mixed, replace(ranged, end_time_to=START + timedelta(days=3)), feature
        )
        is None
    )
