from dataclasses import replace

import numpy as np
import pytest

from app.candle_features.encoding import build_candle_window_feature
from app.shared.enums import CandleInterval, QuerySourceType
from app.similarity_search.adapters.memory_candidates import build_fixture_candidate
from app.similarity_search.models import RankingWeights
from app.similarity_search.ranking_v2 import V2RankingStrategy
from app.similarity_search.turnover import cumulative_turnover, turnover_penalty


def test_equal_time_turnover_is_scale_invariant_and_retains_empty_intervals():
    profiles = cumulative_turnover(
        [
            [1e308, 1e308, 0, 0],
            [1e-308, 1e-308, 0, 0],
            [0, 0, 1, 1],
            [0, 0, 0, 0],
            [0, None, 0, 1],
        ]
    )
    np.testing.assert_array_equal(profiles[0], profiles[1])
    np.testing.assert_allclose(profiles[0, ::16], [0, 0.5, 1, 1, 1])
    assert np.isnan(profiles[-1]).all()
    np.testing.assert_allclose(
        turnover_penalty(profiles[0], profiles[:4]), [0, 0, 0.225, 1]
    )
    assert turnover_penalty(profiles[3], profiles[3]) == 0


def test_price_at_active_times_only_changes_a_joint_price_and_turnover_comparison():
    seed = build_fixture_candidate(
        "source", "BTCUSDT", CandleInterval.ONE_DAY, 24, 0.4, 0.6
    )
    q = [
        replace(bar, quote_volume=1 if i < 12 else 1000)
        for i, bar in enumerate(seed.candles)
    ]
    changed = [
        replace(
            bar,
            open=bar.open * 2,
            high=bar.high * 2,
            low=bar.low * 2,
            close=bar.close * 2,
        )
        if 14 <= i <= 17
        else bar
        for i, bar in enumerate(q)
    ]
    feature = build_candle_window_feature(q, 24)
    ranker = V2RankingStrategy()

    def score(bars, weights):
        candidate = replace(seed, candles=bars, persisted_feature=None)
        return ranker.score(
            q, candidate, weights, QuerySourceType.DB_OHLCV, feature
        ).scores

    pure = RankingWeights(0, 0, 0, 1, 0)
    joint = RankingWeights(0.6, 0, 0, 0.4, 0)
    assert score(q, pure).total == score(changed, pure).total == 1.0
    assert score(q, joint).volume_pattern == 1.0
    assert score(changed, joint).volume_pattern < 1.0
    assert score([replace(bar, quote_volume=0) for bar in changed], pure).total == 0
    missing = q.copy()
    missing[1] = replace(missing[1], quote_volume=None)
    assert score(missing, joint).total == pytest.approx(1.0)
