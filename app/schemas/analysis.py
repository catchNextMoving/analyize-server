from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import (
    AssetScope,
    CandleInterval,
    DistanceMetric,
    InstrumentTypeScope,
    QuerySourceType,
    SearchProfile,
    SearchStatus,
    SymbolMode,
    TimeframeMode,
    WarningCode,
)
from app.domain.models import FEATURE_VERSION


class DateRange(BaseModel):
    start_time: datetime
    end_time: datetime


class SearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    market_types: list[str] = Field(default_factory=list)
    timeframe_mode: TimeframeMode = TimeframeMode.ANY_TIMEFRAME
    symbol_mode: SymbolMode = SymbolMode.ANY_SYMBOL
    asset_scope: AssetScope = AssetScope.ANY_ASSET_CLASS
    instrument_type_scope: InstrumentTypeScope = InstrumentTypeScope.ANY
    start_time_from: datetime | None = None
    end_time_to: datetime | None = None
    exclude_symbols: list[str] = Field(default_factory=list)
    min_avg_quote_volume: float | None = Field(default=None, ge=0)
    min_max_quote_volume: float | None = Field(default=None, ge=0)
    min_total_quote_volume: float | None = Field(default=None, ge=0)
    min_volume_spike_ratio: float | None = Field(default=None, ge=0)


class RerankWeights(BaseModel):
    price_shape: float = Field(default=0.3, ge=0)
    candle_shape: float = Field(default=0.3, ge=0)
    wick: float = Field(default=0.2, ge=0)
    volume_pattern: float = Field(default=0.15, ge=0)
    volatility: float = Field(default=0.05, ge=0)


class SearchOptionRequest(BaseModel):
    search_profile: SearchProfile | None = None
    window_size: int | None = Field(default=None)
    distance_metric: DistanceMetric = DistanceMetric.L2
    top_k: int = Field(default=1500, ge=1, le=3000)
    filters: SearchFilters = Field(default_factory=SearchFilters)
    rerank_weights: RerankWeights = Field(default_factory=RerankWeights)


class AnalysisSearchRequest(BaseModel):
    request_id: str
    thread_id: str | None = None
    user_message_id: str | None = None
    image_ref: str | None = None
    prompt_text: str | None = None
    symbol: str | None = None
    interval: CandleInterval | None = None
    date_range: DateRange | None = None
    search_options: SearchOptionRequest = Field(default_factory=SearchOptionRequest)


class WarningMessage(BaseModel):
    code: WarningCode
    message: str | None = None


class QuerySummary(BaseModel):
    symbol: str
    interval: CandleInterval
    range_start: datetime
    range_end: datetime
    detected_candle_count: int
    search_profile: SearchProfile
    window_size: int
    distance_metric: DistanceMetric
    feature_version: str = FEATURE_VERSION


class ResultWindow(BaseModel):
    search_profile: SearchProfile
    window_size: int


class ResultScores(BaseModel):
    total: float = Field(ge=0, le=1)
    price_shape: float = Field(ge=0, le=1)
    candle_shape: float = Field(ge=0, le=1)
    wick: float = Field(ge=0, le=1)
    volatility: float = Field(ge=0, le=1)
    volume_pattern: float = Field(ge=0, le=1)


class ResultMetadata(BaseModel):
    market_type: str | None = None
    price_change_pct: float | None = None
    volatility: float | None = None
    avg_quote_volume: float | None = None
    max_quote_volume: float | None = None
    total_quote_volume: float | None = None
    volume_spike_ratio: float | None = None
    volume_trend_slope: float | None = None
    feature_version: str = FEATURE_VERSION


class SearchResult(BaseModel):
    rank: int = Field(ge=1)
    symbol: str
    interval: CandleInterval
    start_time: datetime
    end_time: datetime
    window: ResultWindow
    distance: float
    score: float = Field(ge=0, le=1)
    scores: ResultScores
    metadata: ResultMetadata
    chart_data_ref: str
    explanation: str | None = None


class AnalysisSearchResponse(BaseModel):
    status: SearchStatus
    request_id: str
    search_profile: SearchProfile | None = None
    query_source: QuerySourceType | None = None
    query: QuerySummary | None = None
    search_options: SearchOptionRequest | None = None
    warnings: list[WarningMessage] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    results: list[SearchResult] = Field(default_factory=list)
