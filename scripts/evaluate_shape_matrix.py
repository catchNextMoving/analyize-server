"""Run live Binance search for each supported interval and query length.

Write one JSONL row per request, including timeouts and empty results. Use
different output files for each revision/split. No provider calls are needed.
"""

import argparse
import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from math import dist, log, sqrt
from pathlib import Path
from statistics import mean
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.postgres import PostgresConnectionFactory  # noqa: E402
from app.application.pipeline_policy import V2_DEFAULT_RERANK_WEIGHTS  # noqa: E402
from app.candle_features.encoding import (  # noqa: E402
    build_candle_window_feature,
    resample_series,
)
from app.candle_features.models import SUPPORTED_WINDOW_SIZES  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.market_data.intervals import interval_duration  # noqa: E402
from app.shared.enums import CandleInterval  # noqa: E402
from app.shared.external_io import RepositoryError  # noqa: E402
from app.similarity_search.adapters.postgres_rows import (
    _fetch_candidate_candles_batch,  # noqa: E402
)
from app.similarity_search.adapters.postgres_v2 import (
    PostgresV2CandidateSearchRepository,  # noqa: E402
)
from app.similarity_search.diversity import select_diverse_results  # noqa: E402
from app.similarity_search.models import SearchOptions  # noqa: E402
from app.similarity_search.ranking import RankingService  # noqa: E402
from app.similarity_search.ranking_models import RankingWeights  # noqa: E402
from app.similarity_search.ranking_v2 import V2RankingStrategy  # noqa: E402


def cases(split):
    minute_symbol, symbols, anchor = {
        "discovery": (
            "BTCUSDT",
            ("BTCUSDT", "SOLUSDT", "BNBUSDT"),
            datetime(2025, 8, 4, tzinfo=UTC),
        ),
        "holdout": (
            "ETHUSDT",
            ("XRPUSDT", "ADAUSDT", "DOGEUSDT"),
            datetime(2026, 8, 3, tzinfo=UTC),
        ),
        "confirmation": (
            "BTCUSDT",
            ("LINKUSDT", "LTCUSDT", "AVAXUSDT"),
            datetime(2025, 3, 17, tzinfo=UTC),
        ),
        "replication": (
            "ETHUSDT",
            ("DOTUSDT", "TRXUSDT", "ATOMUSDT"),
            datetime(2026, 1, 12, tzinfo=UTC),
        ),
        "audit": (
            "BTCUSDT",
            ("NEARUSDT", "AAVEUSDT", "BCHUSDT"),
            datetime(2025, 11, 23, tzinfo=UTC),
        ),
        "validation": (
            "ETHUSDT",
            ("FILUSDT", "UNIUSDT", "ICPUSDT"),
            datetime(2026, 5, 17, tzinfo=UTC),
        ),
    }[split]
    for i, interval in enumerate(
        map(CandleInterval, ("5m", "15m", "30m", "1h", "4h", "1d", "3d", "1w"))
    ):
        for j, size in enumerate(SUPPORTED_WINDOW_SIZES):
            market = ("SPOT", "USD_M_FUTURES")[(i + j + int(split == "discovery")) % 2]
            symbol = minute_symbol if i < 3 else symbols[(j + i) % len(symbols)]
            yield (
                interval,
                size,
                symbol,
                market,
                anchor - timedelta(days=13 * j + 3 * i),
            )


class IncompleteSource(ValueError):
    """Requested chart lacks the contiguous source bars needed to evaluate it."""


def read_source(connection, symbol, market, interval, size, end):
    row = connection.execute(
        "select id from market_symbol where exchange='BINANCE' and symbol=%s and market_type=%s",
        (symbol, market),
    ).fetchone()
    if row is None: raise IncompleteSource("Benchmark source listing missing")  # fmt: skip # noqa: E701
    latest = connection.execute(
        "select open_time from kline_candle where market_symbol_id=%s and interval_code=%s "
        "and open_time <= %s order by open_time desc limit 1",
        (row["id"], interval.value, end - interval_duration(interval)),
    ).fetchone()
    if latest is None: raise IncompleteSource("Benchmark source has no bars before cutoff")  # fmt: skip # noqa: E701
    stop = latest["open_time"] + interval_duration(interval)
    start = stop - size * interval_duration(interval)
    (bars,) = _fetch_candidate_candles_batch(
        connection,
        [
            dict(
                market_symbol_id=row["id"],
                interval_code=interval.value,
                window_start_time=start,
                window_end_time=stop,
            )
        ],
        completed_only=True,
    )
    if len(bars) != size or any(
        b.open_time != start + k * interval_duration(interval)
        for k, b in enumerate(bars)
    ):
        raise IncompleteSource(
            f"Incomplete source series for {symbol} {market} {interval} {start}"
        )
    return bars


def project(values, low, high):
    normalized = (
        [(v - low) / (high - low) for v in values]
        if high > low
        else [0.5] * len(values)
    )
    return resample_series(normalized, 96)


def visual_channels(bars):
    closes = [log(b.close) for b in bars]
    low, high = min(log(b.low) for b in bars), max(log(b.high) for b in bars)
    ohlc = [
        project([log(getattr(b, name)) for b in bars], low, high)
        for name in ("open", "high", "low", "close")
    ]
    return project(closes, min(closes), max(closes)), ohlc


def evaluate_case(repository, bars, interval, top_k, cross_interval=False):
    feature = build_candle_window_feature(bars)
    options = SearchOptions(
        top_k=top_k,
        candidate_pool_size=top_k * 10,
        candidate_intervals=tuple(CandleInterval) if cross_interval else (interval,),
        market_types=("SPOT", "USD_M_FUTURES"),
        end_time_to=bars[0].open_time,
    )
    target, geometry = visual_channels(bars)
    started = perf_counter()
    pool = repository.search(feature, interval, options)
    ranking = RankingService(V2RankingStrategy()).rerank(
        bars, pool, RankingWeights(**V2_DEFAULT_RERANK_WEIGHTS), query_feature=feature
    )
    results = select_diverse_results(ranking, top_k)
    elapsed = perf_counter() - started
    measurements = []
    for r in results:
        candidate = r.candidate
        curve, channels = visual_channels(candidate.candles)
        if candidate.end_time > bars[0].open_time:
            raise ValueError("Candidate extends into query period")
        measurements.append(
            dict(
                symbol=candidate.symbol,
                market=candidate.market_type,
                interval=candidate.interval.value,
                size=candidate.window_size,
                start=candidate.start_time.isoformat(),
                end=candidate.end_time.isoformat(),
                score=r.score,
                components=asdict(r.scores),
                close_rmse=dist(target, curve) / sqrt(len(curve)),
                ohlc_rmse=sqrt(
                    mean(
                        dist(a, b) ** 2 / len(a)
                        for a, b in zip(geometry, channels, strict=True)
                    )
                ),
                curve=[round(v, 5) for v in curve],
            )
        )
    return dict(
        status="ok" if results else "not_found",
        seconds=elapsed,
        candidates=len(pool),
        source_curve=[round(v, 5) for v in target],
        results=measurements,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "split",
        choices=(
            "discovery",
            "holdout",
            "confirmation",
            "replication",
            "audit",
            "validation",
        ),
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--top-k", type=int, choices=(10, 20, 30), default=10)
    parser.add_argument("--interval", choices=[v.value for v in CandleInterval])
    parser.add_argument("--size", type=int, choices=SUPPORTED_WINDOW_SIZES)
    parser.add_argument("--cross-interval", action="store_true")
    args = parser.parse_args()
    settings = get_settings()
    factory = PostgresConnectionFactory(settings)
    repository = PostgresV2CandidateSearchRepository(
        factory,
        hnsw_ef_search=settings.search_hnsw_ef_search,
        hnsw_max_scan_tuples=settings.search_hnsw_max_scan_tuples,
    )
    try:
        with args.output.open("x", encoding="utf-8") as output:
            for interval, size, symbol, market, end in cases(args.split):
                if args.interval and interval.value != args.interval: continue  # fmt: skip # noqa: E701
                if args.size and size != args.size: continue  # fmt: skip # noqa: E701
                started = perf_counter()
                record = dict(
                    interval=interval.value,
                    size=size,
                    symbol=symbol,
                    market=market,
                    end=end.isoformat(),
                )
                try:
                    with factory.connect() as connection:
                        bars = read_source(
                            connection, symbol, market, interval, size, end
                        )
                    record["start"] = bars[0].open_time.isoformat()
                    record.update(
                        evaluate_case(
                            repository, bars, interval, args.top_k, args.cross_interval
                        )
                    )
                except (RepositoryError, IncompleteSource) as error:
                    record.update(
                        status=type(error).__name__, seconds=perf_counter() - started
                    )
                print(json.dumps(record), file=output, flush=True)
                print(
                    interval.value,
                    size,
                    record["status"],
                    round(record["seconds"], 1),
                    flush=True,
                )
    finally:
        factory.close()


if __name__ == "__main__": main()  # fmt: skip # noqa: E701
