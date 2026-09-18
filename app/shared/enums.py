from enum import StrEnum


class AccountTier(StrEnum):
    FREE = "FREE"
    PAID = "PAID"


class SearchStatus(StrEnum):
    OK = "ok"
    NEEDS_CLARIFICATION = "needs_clarification"
    INVALID_REQUEST = "invalid_request"
    NOT_FOUND = "not_found"
    FAILED = "failed"


class MissingFieldCode(StrEnum):
    SYMBOL = "symbol"
    TIMEFRAME = "timeframe"
    ASSET_CLASS = "asset_class"
    INSTRUMENT_TYPE = "instrument_type"
    PRODUCT_FORM = "product_form"
    IMAGE = "image"


class ResultSetStatus(StrEnum):
    SUCCEEDED = "succeeded"
    NOT_FOUND = "not_found"


class CandleInterval(StrEnum):
    ONE_HOUR = "1h"
    FOUR_HOURS = "4h"
    ONE_DAY = "1d"
    THREE_DAYS = "3d"
    ONE_WEEK = "1w"
    FIVE_MINUTES = "5m"
    FIFTEEN_MINUTES = "15m"
    THIRTY_MINUTES = "30m"


MINUTE_CANDLE_INTERVALS = frozenset(
    {
        CandleInterval.FIVE_MINUTES,
        CandleInterval.FIFTEEN_MINUTES,
        CandleInterval.THIRTY_MINUTES,
    }
)


class DistanceMetric(StrEnum):
    L2 = "l2"
    COSINE = "cosine"


class SearchProfile(StrEnum):
    FIXED_WINDOW = "fixed_window"


class TimeframeMode(StrEnum):
    ANY_TIMEFRAME = "ANY_TIMEFRAME"
    EXACT_TIMEFRAME = "EXACT_TIMEFRAME"
    SAME_TIME_UNIT = "SAME_TIME_UNIT"


class SymbolMode(StrEnum):
    ANY_SYMBOL = "ANY_SYMBOL"
    SAME_SYMBOL_ONLY = "SAME_SYMBOL_ONLY"


class AssetScope(StrEnum):
    ANY_ASSET_CLASS = "ANY_ASSET_CLASS"
    SAME_ASSET_CLASS = "SAME_ASSET_CLASS"


class InstrumentTypeScope(StrEnum):
    ANY = "ANY"
    SAME_INSTRUMENT_TYPE = "SAME_INSTRUMENT_TYPE"


class ProductForm(StrEnum):
    CASH = "cash"
    DERIVATIVE = "derivative"
    UNKNOWN = "unknown"


class ProductFormScope(StrEnum):
    ANY = "ANY"
    SAME_PRODUCT_FORM = "SAME_PRODUCT_FORM"


class QuerySourceType(StrEnum):
    DB_OHLCV = "db_ohlcv"
    DB_OHLCV_WITH_IMAGE_TAIL = "db_ohlcv_with_image_tail"
    IMAGE_EXTRACTED = "image_extracted"


class ExtractionMethod(StrEnum):
    DATABASE = "database"
    DATABASE_WITH_IMAGE_TAIL = "database_with_image_tail"
    IMAGE_FALLBACK = "image_fallback"


class WarningCode(StrEnum):
    IMAGE_REPLACEMENT_REQUIRED = "image_replacement_required"
    IMAGE_VALIDATION_FAILED = "image_validation_failed"
    LOW_IMAGE_QUALITY = "low_image_quality"
    MISSING_CHART_METADATA = "missing_chart_metadata"
    METADATA_EXTRACTION_FAILED = "metadata_extraction_failed"
    LOW_METADATA_CONFIDENCE = "low_metadata_confidence"
    DB_OHLCV_NOT_FOUND = "db_ohlcv_not_found"
    DB_OHLCV_PARTIAL_COVERAGE = "db_ohlcv_partial_coverage"
    DB_OHLCV_RECENT_LAG = "db_ohlcv_recent_lag"
    IMAGE_TAIL_PATCHED = "image_tail_patched"
    IMAGE_TAIL_PATCH_FAILED = "image_tail_patch_failed"
    IMAGE_EXTRACTED_FALLBACK = "image_extracted_fallback"
    IMAGE_CANDLE_EXTRACTION_FAILED = "image_candle_extraction_failed"
    UNSUPPORTED_SYMBOL = "unsupported_symbol"
    PARTIAL_DATE_RANGE = "partial_date_range"
    LOW_CANDIDATE_COUNT = "low_candidate_count"
    FEATURE_TABLE_NOT_FOUND = "feature_table_not_found"
    CANDIDATE_SEARCH_FAILED = "candidate_search_failed"
    MARKET_DATA_LOOKUP_FAILED = "market_data_lookup_failed"
    MARKET_SYMBOL_LOOKUP_FAILED = "market_symbol_lookup_failed"
    RANKING_FAILED = "ranking_failed"
    INVALID_SEARCH_OPTION = "invalid_search_option"
    DEVELOPMENT_ADAPTER = "development_adapter"
    SEARCH_INTENT_INTERPRETATION_FAILED = "search_intent_interpretation_failed"
    LOW_SEARCH_INTENT_CONFIDENCE = "low_search_intent_confidence"
    UNSUPPORTED_SEARCH_INTENT = "unsupported_search_intent"
    ACCOUNT_TIER_RESTRICTED = "account_tier_restricted"
