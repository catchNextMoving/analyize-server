"""Derive self-match exclusion from an identified source chart and its known date range."""

from dataclasses import replace

from app.contracts.search import SearchContext
from app.shared.enums import CandleInterval
from app.similarity_search.models import QueryWindowExclusion, SearchOptions


def exclude_source_window(
    options: SearchOptions, context: SearchContext
) -> SearchOptions:
    if context.search_pipeline_version != "v2":
        return options
    exchange = (
        context.source_chart.exchange if context.source_chart is not None else None
    )
    if not all(
        (
            context.symbol,
            exchange,
            context.timeframe,
            context.range_start,
            context.range_end,
        )
    ):
        return options
    try:
        interval = CandleInterval(context.timeframe)
    except ValueError:
        return options
    return replace(
        options,
        query_window_exclusion=QueryWindowExclusion(
            symbol=context.symbol,
            exchange=exchange,
            market_type=context.market_type,
            interval=interval,
            start_time=context.range_start,
            end_time=context.range_end,
        ),
    )
