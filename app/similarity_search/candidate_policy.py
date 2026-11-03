from app.market_data.shape_identity import shape_symbol
from app.similarity_search.models import CandidateSegment, SearchOptions
from app.similarity_search.policy import is_supported_short_interval_market


def passes_candidate_filters(
    candidate: CandidateSegment, options: SearchOptions
) -> bool:
    if not is_supported_short_interval_market(
        interval=candidate.interval,
        exchange=candidate.listing.exchange,
        symbol=candidate.symbol,
        market_type=candidate.listing.market_type,
    ):
        return False
    if options.include_symbols and candidate.symbol not in options.include_symbols:
        return False
    exclusion = options.query_window_exclusion
    if exclusion is not None and (
        shape_symbol(candidate.symbol, candidate.listing.exchange)
        == shape_symbol(exclusion.symbol, exclusion.exchange)
        and (candidate.listing.exchange or "").upper() == exclusion.exchange
        and candidate.interval == exclusion.interval
        and candidate.start_time < exclusion.end_time
        and candidate.end_time > exclusion.start_time
    ):
        return False
    if candidate.symbol in options.exclude_symbols:
        return False
    if (
        options.market_types
        and (candidate.market_type or "").upper() not in options.market_types
    ):
        return False
    if (
        options.asset_classes
        and candidate.listing.asset_class.lower() not in options.asset_classes
    ):
        return False
    if (
        options.instrument_types
        and (candidate.listing.instrument_type or "").lower()
        not in options.instrument_types
    ):
        return False
    if (
        options.product_forms
        and candidate.listing.product_form not in options.product_forms
    ):
        return False
    if options.start_time_from and candidate.start_time < options.start_time_from:
        return False
    if options.end_time_to and candidate.end_time > options.end_time_to:
        return False
    if not _passes_min(candidate.avg_quote_volume, options.min_avg_quote_volume):
        return False
    if not _passes_min(candidate.max_quote_volume, options.min_max_quote_volume):
        return False
    if not _passes_min(candidate.total_quote_volume, options.min_total_quote_volume):
        return False
    if not _passes_min(candidate.volume_spike_ratio, options.min_volume_spike_ratio):
        return False
    return True


def _passes_min(value: float | None, threshold: float | None) -> bool:
    if threshold is None:
        return True
    return value is not None and value >= threshold
