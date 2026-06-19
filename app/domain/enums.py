from enum import StrEnum


class SearchStatus(StrEnum):
    OK = "ok"
    NEEDS_CLARIFICATION = "needs_clarification"
    INVALID_REQUEST = "invalid_request"
    NOT_FOUND = "not_found"
    FAILED = "failed"


class CandleInterval(StrEnum):
    ONE_HOUR = "1h"
    FOUR_HOURS = "4h"
    ONE_DAY = "1d"
    THREE_DAYS = "3d"
    ONE_WEEK = "1w"


class DistanceMetric(StrEnum):
    L2 = "l2"
    COSINE = "cosine"


class QuerySourceType(StrEnum):
    DB_OHLCV = "db_ohlcv"
    IMAGE_EXTRACTED = "image_extracted"
