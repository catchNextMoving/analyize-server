"""Compare live V2 results with every eligible native window in a finite Binance history.

Run with the normal local search DB settings and a split of discovery or holdout.
Dates use UTC. Output is JSON so two revisions can be compared by query identity.
"""

import argparse
import json
import sys
from datetime import UTC, datetime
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
from app.market_data.listings import candidate_listing_from_market  # noqa: E402
from app.shared.enums import CandleInterval, SearchProfile  # noqa: E402
from app.shared.external_io import RepositoryTimeout  # noqa: E402
from app.similarity_search.adapters.postgres_rows import (
    _fetch_candidate_candles_batch,  # noqa: E402
)
from app.similarity_search.adapters.postgres_v2 import (
    PostgresV2CandidateSearchRepository,  # noqa: E402
)
from app.similarity_search.diversity import select_diverse_results  # noqa: E402
from app.similarity_search.models import CandidateSegment, SearchOptions  # noqa: E402
from app.similarity_search.ranking import RankingService  # noqa: E402
from app.similarity_search.ranking_models import RankingWeights  # noqa: E402
from app.similarity_search.ranking_v2 import V2RankingStrategy  # noqa: E402

SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT")
MARKETS = ("SPOT", "USD_M_FUTURES")
AUDIT_SYMBOLS = ("LINKUSDT", "LTCUSDT", "DOTUSDT", "ADAUSDT")


def queries(split):
    names, months = {
        "discovery": (SYMBOLS[:2], (1, 3)),
        "holdout": (SYMBOLS[2:], (5, 7, 9, 11)),
        "audit": (AUDIT_SYMBOLS, (2, 8)),
        "minutes": (SYMBOLS[:2], (4, 6, 8, 10)),
        "calendar": (SYMBOLS[:2], (3, 7)),
    }[split]
    for index, month in enumerate(months):
        for side, symbol in enumerate(names):
            yield (
                symbol,
                MARKETS[(index + side) % 2],
                datetime(2026 if split == "calendar" else 2025, month, 1, tzinfo=UTC),
            )


class IncompleteBenchmarkHistory(ValueError):
    """The selected Binance series contains fewer contiguous closed bars than requested."""


def fetch_bars(connection, listings, start, end, interval):
    step = interval_duration(interval)
    windows = [
        dict(
            market_symbol_id=row["id"],
            interval_code=interval.value,
            window_start_time=start,
            window_end_time=end,
        )
        for row in listings
    ]
    series = _fetch_candidate_candles_batch(connection, windows, completed_only=True)
    for bars in series:
        if len(bars) != (end - start) // step or any(
            bar.open_time != bars[0].open_time + i * step for i, bar in enumerate(bars)
        ):
            raise IncompleteBenchmarkHistory("Incomplete candle history for benchmark")
    return series


def curve(candles):
    values = [log(c.close) for c in candles]
    low = min(values)
    span = max(values) - low
    return [(value - low) / span for value in values] if span else [0.5] * len(values)


def identity(candidate):
    return (
        candidate.symbol,
        candidate.market_type,
        candidate.start_time,
        candidate.window_size,
    )


def describe(key, curves, errors):
    symbol, market, start, size = key
    return dict(
        symbol=symbol,
        market=market,
        size=size,
        start=start.astimezone(UTC).isoformat(),
        rmse=errors[key],
        curve=[round(value, 5) for value in curves[key]],
    )


def oracle_keys(errors, step):
    selected = []
    for symbol, market, start, size in sorted(errors, key=errors.__getitem__):
        if any(
            symbol == other
            and min(start + size * step, previous + other_size * step)
            - max(start, previous)
            > min(size, other_size) * step / 2
            for other, _, previous, other_size in selected
        ):
            continue
        selected.append((symbol, market, start, size))
        if len(selected) == 5:
            break
    return selected


def exhaustive_candidate(row, bars, interval):
    listing = candidate_listing_from_market(
        exchange="BINANCE", market_type=row["market_type"], symbol=row["symbol"]
    )
    return CandidateSegment(
        candidate_id=f"{listing.listing_id}:{bars[0].open_time.isoformat()}:{len(bars)}",
        listing=listing,
        interval=interval,
        search_profile=SearchProfile.FIXED_WINDOW,
        window_size=len(bars),
        start_time=bars[0].open_time,
        end_time=bars[-1].close_time,
        candles=bars,
        vector_distance=0,
        persisted_feature=build_candle_window_feature(bars, len(bars)),
    )


def evaluate(
    split,
    mode,
    compare_exhaustive_ranker=False,
    interval=CandleInterval.ONE_DAY,
    size=24,
    query_year=None,
):
    settings = get_settings()
    factory = PostgresConnectionFactory(settings)
    symbols = {
        "audit": AUDIT_SYMBOLS,
        "minutes": SYMBOLS[:2],
        "calendar": SYMBOLS[:2],
    }.get(split, SYMBOLS)
    eligible_sizes = [n for n in SUPPORTED_WINDOW_SIZES if 0.75 <= n / size <= 1.34]
    step = interval_duration(interval)
    history_start = datetime(2023 if split == "audit" else 2024, 1, 1, tzinfo=UTC)
    if split == "minutes": history_start = datetime(2025, 1, 15, tzinfo=UTC)  # fmt: skip # noqa: E701
    if split == 'calendar': history_start = datetime(2020, 2, 1, tzinfo=UTC)  # fmt: skip # noqa: E701
    history_end = (
        history_start + (158 if split == "calendar" or size >= 72 else 366) * step
    )
    options = SearchOptions(
        top_k=10,
        candidate_pool_size=100,
        include_symbols=() if split == "minutes" else symbols,
        market_types=MARKETS,
        candidate_intervals=(interval,),
        start_time_from=history_start,
        end_time_to=history_end,
    )
    repository = PostgresV2CandidateSearchRepository(
        factory,
        retrieval_mode=mode,
        hnsw_ef_search=settings.search_hnsw_ef_search,
        hnsw_max_scan_tuples=settings.search_hnsw_max_scan_tuples,
    )
    ranking = RankingService(V2RankingStrategy())
    weights = RankingWeights(**V2_DEFAULT_RERANK_WEIGHTS)
    curves, reports, all_candidates = {}, [], []
    try:
        with factory.connect() as connection:
            listings = connection.execute(
                "select id,symbol,market_type from market_symbol where exchange='BINANCE' and symbol=any(%s) "
                "and market_type=any(%s) order by symbol,market_type",
                (list(symbols), list(MARKETS)),
            ).fetchall()
            if {(r["symbol"], r["market_type"]) for r in listings} != {
                (s, m) for s in symbols for m in MARKETS
            } or len(listings) != len(symbols) * len(MARKETS):
                raise ValueError("Missing benchmark listing")
            for row, bars in zip(
                listings,
                fetch_bars(connection, listings, history_start, history_end, interval),
                strict=True,
            ):
                for native_size in eligible_sizes:
                    for i in range(len(bars) - native_size + 1):
                        window = bars[i : i + native_size]
                        if window[-1].close_time > history_end: continue  # fmt: skip # noqa: E701
                        key = (
                            row["symbol"],
                            row["market_type"],
                            window[0].open_time,
                            native_size,
                        )
                        curves[key] = curve(window)
                        if compare_exhaustive_ranker: all_candidates.append(exhaustive_candidate(row,window,interval))  # fmt: skip # noqa: E701
        for symbol, market, start in queries(split):
            row = next(
                r
                for r in listings
                if (r["symbol"], r["market_type"]) == (symbol, market)
            )
            if query_year is not None: start = start.replace(year=query_year)  # fmt: skip # noqa: E701
            if split == 'calendar': start -= size * step  # fmt: skip # noqa: E701
            try:
                with factory.connect() as connection:
                    (bars,) = fetch_bars(
                        connection, [row], start, start + size * step, interval
                    )
            except IncompleteBenchmarkHistory:
                reports.append(
                    dict(
                        symbol=symbol,
                        market=market,
                        start=start.isoformat(),
                        status="incomplete_source",
                    )
                )
                continue
            if bars[0].open_time < history_end: raise ValueError('Candidate history overlaps the benchmark query')  # fmt: skip # noqa: E701
            target = curve(bars)
            errors = {
                key: dist(
                    resample_series(target, max(size, len(values))),
                    resample_series(values, max(size, len(values))),
                )
                / sqrt(max(size, len(values)))
                for key, values in curves.items()
            }
            oracle = oracle_keys(errors, step)
            feature = build_candle_window_feature(bars, size)
            before = perf_counter()
            record = dict(
                symbol=symbol,
                market=market,
                start=bars[0].open_time.astimezone(UTC).isoformat(),
                curve=[round(value, 5) for value in target],
            )
            try:
                pool = repository.search(feature, interval, options)
            except RepositoryTimeout:
                reports.append(
                    {**record, "status": "timeout", "seconds": perf_counter() - before}
                )
                continue
            scored = ranking.rerank(bars, pool, weights, query_feature=feature)
            ranked = select_diverse_results(scored, options.top_k)
            scored_keys = {identity(r.candidate) for r in scored}
            elapsed = perf_counter() - before
            pool_keys = {identity(c) for c in pool}
            final_ranks = {identity(r.candidate): r.rank for r in ranked}
            top = [identity(r.candidate) for r in ranked[:5]]
            if compare_exhaustive_ranker:
                reference = select_diverse_results(
                    ranking.rerank(
                        bars, all_candidates, weights, query_feature=feature
                    ),
                    5,
                )
                full_keys = [identity(r.candidate) for r in reference]
                record["exhaustive_ranking"] = dict(
                    top1_matches=bool(top and top[0] == full_keys[0]),
                    top5_matches=len(set(top) & set(full_keys)),
                    reference_count=len(full_keys),
                    candidates_found=len(pool_keys & set(full_keys)),
                    candidates_scored=len(scored_keys & set(full_keys)),
                    top1_score=reference[0].score,
                    returned_top1_score=ranked[0].score if ranked else None,
                    top5=[
                        {
                            **describe(k, curves, errors),
                            "rank": final_ranks.get(k),
                            "in_pool": k in pool_keys,
                        }
                        for k in full_keys
                    ],
                )
            reports.append(
                dict(
                    **record,
                    status="ok" if top else "not_found",
                    seconds=elapsed,
                    candidates=len(pool),
                    scored_candidates=len(scored_keys),
                    oracle_in_pool=len(set(oracle) & pool_keys),
                    recall5=len(set(oracle) & set(top)) / len(oracle),
                    top5_rmse=mean(errors[k] for k in top) if len(top) == 5 else None,
                    results=[describe(k, curves, errors) for k in top],
                    oracle=[
                        {
                            **describe(k, curves, errors),
                            "in_pool": k in pool_keys,
                            "rank": final_ranks.get(k),
                        }
                        for k in oracle
                    ],
                )
            )
    finally:
        factory.close()
    return dict(
        split=split,
        mode=mode,
        interval=interval.value,
        size=size,
        history_start=history_start.isoformat(),
        history_end=history_end.isoformat(),
        windows=len(curves),
        queries=reports,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "split", choices=("discovery", "holdout", "audit", "minutes", "calendar")
    )
    parser.add_argument(
        "--interval", choices=[v.value for v in CandleInterval], default="1d"
    )
    parser.add_argument("--size", type=int, choices=SUPPORTED_WINDOW_SIZES, default=24)
    parser.add_argument("--query-year", type=int)
    parser.add_argument("--mode", choices=("ann", "exact"), default="ann")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--exhaustive-ranker",
        action="store_true",
        help="Also rank every eligible native candle window with this checkout's full score",
    )
    args = parser.parse_args()
    if (args.split == "minutes") != (args.interval in ("5m","15m","30m")): parser.error("Use the minutes split with a minute interval")  # fmt: skip # noqa: E701
    if (args.split == "calendar") != (args.interval in ("3d","1w")): parser.error("Use the calendar split with 3d or 1w")  # fmt: skip # noqa: E701
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(
            evaluate(
                args.split,
                args.mode,
                args.exhaustive_ranker,
                CandleInterval(args.interval),
                args.size,
                args.query_year,
            ),
            output,
            indent=2,
        )
