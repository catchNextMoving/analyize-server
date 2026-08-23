from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.enums import (
    AssetScope,
    CandleInterval,
    DistanceMetric,
    ExtractionMethod,
    InstrumentTypeScope,
    ProductForm,
    ProductFormScope,
    QuerySourceType,
    ResultSetStatus,
    SearchProfile,
    SearchStatus,
    SymbolMode,
    TimeframeMode,
    WarningCode,
)
from app.domain.models import DEFAULT_RESULT_LIMIT, FEATURE_VERSION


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
    product_form_scope: ProductFormScope = ProductFormScope.ANY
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
    top_k: int = Field(default=DEFAULT_RESULT_LIMIT, ge=1, le=3000)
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
    source_chart: SourceChart | None = Field(
        default=None,
        serialization_alias="sourceChart",
        validation_alias="sourceChart",
    )
    search_options: SearchOptionRequest = Field(default_factory=SearchOptionRequest)


class WarningMessage(BaseModel):
    code: WarningCode
    message: str | None = None


class QuerySummary(BaseModel):
    symbol: str | None = None
    interval: CandleInterval | None = None
    range_start: datetime | None = None
    range_end: datetime | None = None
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
    model_config = ConfigDict(populate_by_name=True)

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
    candidate_listing: CandidateListing = Field(
        serialization_alias="candidateListing",
        validation_alias="candidateListing",
    )
    chart_data_ref: str
    explanation: str | None = None


class PatternPoint(BaseModel):
    x: int
    y: float


class InputPattern(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    asset_class: str = Field(serialization_alias="assetClass", validation_alias="assetClass")
    market: str
    symbol: str | None = None
    exchange: str | None = None
    timeframe: str | None = None
    instrument_type: str | None = Field(
        default=None,
        serialization_alias="instrumentType",
        validation_alias="instrumentType",
    )
    product_form: ProductForm | None = Field(
        default=None,
        serialization_alias="productForm",
        validation_alias="productForm",
    )
    data_provider: str | None = Field(
        default=None,
        serialization_alias="dataProvider",
        validation_alias="dataProvider",
    )
    point_count: int = Field(serialization_alias="pointCount", validation_alias="pointCount", ge=0)
    extraction_confidence: float | None = Field(
        default=None,
        serialization_alias="extractionConfidence",
        validation_alias="extractionConfidence",
        ge=0,
        le=1,
    )
    extraction_method: ExtractionMethod | None = Field(
        default=None,
        serialization_alias="extractionMethod",
        validation_alias="extractionMethod",
    )
    source_chart: SourceChart | None = Field(
        default=None,
        serialization_alias="sourceChart",
        validation_alias="sourceChart",
    )
    points: list[PatternPoint] = Field(default_factory=list)


class SourceChart(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    source_type: str = Field(default="image", serialization_alias="sourceType", validation_alias="sourceType")
    asset_class: str = Field(default="unknown", serialization_alias="assetClass", validation_alias="assetClass")
    instrument_name: str | None = Field(
        default=None,
        serialization_alias="instrumentName",
        validation_alias="instrumentName",
    )
    symbol: str | None = None
    exchange: str | None = None
    interval: CandleInterval | None = None
    date_range: DateRange | None = Field(
        default=None,
        serialization_alias="dateRange",
        validation_alias="dateRange",
    )
    instrument_type: str | None = Field(
        default=None,
        serialization_alias="instrumentType",
        validation_alias="instrumentType",
    )
    product_form: ProductForm | None = Field(
        default=None,
        serialization_alias="productForm",
        validation_alias="productForm",
    )
    chart_type: str | None = Field(
        default=None,
        serialization_alias="chartType",
        validation_alias="chartType",
    )
    confidence: float | None = Field(default=None, ge=0, le=1)
    visible_time_ticks: list[str] = Field(
        default_factory=list,
        serialization_alias="visibleTimeTicks",
        validation_alias="visibleTimeTicks",
    )
    date_range_is_inferred: bool = Field(
        default=False,
        serialization_alias="dateRangeIsInferred",
        validation_alias="dateRangeIsInferred",
    )


class SearchContext(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    request_id: str
    symbol: str | None = None
    timeframe: str | None = None
    market_type: str | None = None
    asset_class: str | None = Field(
        default=None,
        serialization_alias="assetClass",
        validation_alias="assetClass",
    )
    instrument_type: str | None = Field(
        default=None,
        serialization_alias="instrumentType",
        validation_alias="instrumentType",
    )
    product_form: ProductForm | None = Field(
        default=None,
        serialization_alias="productForm",
        validation_alias="productForm",
    )
    range_start: datetime | None = Field(default=None, serialization_alias="rangeStart", validation_alias="rangeStart")
    range_end: datetime | None = Field(default=None, serialization_alias="rangeEnd", validation_alias="rangeEnd")
    query_source: QuerySourceType = Field(serialization_alias="querySource", validation_alias="querySource")
    search_profile: SearchProfile = Field(serialization_alias="searchProfile", validation_alias="searchProfile")
    window_size: int = Field(serialization_alias="windowSize", validation_alias="windowSize")
    distance_metric: DistanceMetric = Field(serialization_alias="distanceMetric", validation_alias="distanceMetric")
    feature_version: str = Field(serialization_alias="featureVersion", validation_alias="featureVersion")
    context_schema_version: str | None = Field(
        default=None,
        serialization_alias="contextSchemaVersion",
        validation_alias="contextSchemaVersion",
    )
    effective_search_options_hash: str | None = Field(
        default=None,
        serialization_alias="effectiveSearchOptionsHash",
        validation_alias="effectiveSearchOptionsHash",
    )
    feature_vector: list[float] = Field(serialization_alias="featureVector", validation_alias="featureVector")
    source_chart: SourceChart | None = Field(
        default=None,
        serialization_alias="sourceChart",
        validation_alias="sourceChart",
    )


class CandidateListing(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    listing_id: str = Field(serialization_alias="listingId", validation_alias="listingId")
    symbol: str
    display_name: str = Field(serialization_alias="displayName", validation_alias="displayName")
    asset_class: str = Field(serialization_alias="assetClass", validation_alias="assetClass")
    exchange: str | None = None
    market_type: str | None = Field(
        default=None,
        serialization_alias="marketType",
        validation_alias="marketType",
    )
    instrument_type: str | None = Field(
        default=None,
        serialization_alias="instrumentType",
        validation_alias="instrumentType",
    )
    product_form: ProductForm = Field(
        serialization_alias="productForm",
        validation_alias="productForm",
    )
    data_provider: str | None = Field(
        default=None,
        serialization_alias="dataProvider",
        validation_alias="dataProvider",
    )
    currency: str | None = None


class ChartTarget(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    listing_id: str = Field(serialization_alias="listingId", validation_alias="listingId")
    timeframe: str
    start_time: int = Field(serialization_alias="startTime", validation_alias="startTime")
    end_time: int = Field(serialization_alias="endTime", validation_alias="endTime")
    highlight_start_time: int = Field(
        serialization_alias="highlightStartTime",
        validation_alias="highlightStartTime",
    )
    highlight_end_time: int = Field(
        serialization_alias="highlightEndTime",
        validation_alias="highlightEndTime",
    )


class ResultTimeWindow(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    start_time: int = Field(serialization_alias="startTime", validation_alias="startTime")
    end_time: int = Field(serialization_alias="endTime", validation_alias="endTime")


class ProgressiveSearchResult(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    rank: int = Field(ge=1)
    similarity_score: float = Field(serialization_alias="similarityScore", validation_alias="similarityScore", ge=0, le=1)
    candidate_listing: CandidateListing = Field(
        serialization_alias="candidateListing",
        validation_alias="candidateListing",
    )
    chart_target: ChartTarget = Field(serialization_alias="chartTarget", validation_alias="chartTarget")
    window: ResultTimeWindow


class ResultSet(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    status: ResultSetStatus
    result_count: int = Field(serialization_alias="resultCount", validation_alias="resultCount", ge=0)
    chart_preview_limit: int = Field(
        default=4,
        serialization_alias="chartPreviewLimit",
        validation_alias="chartPreviewLimit",
        ge=0,
    )
    results: list[ProgressiveSearchResult] = Field(default_factory=list)


class ProgressiveErrorDetail(BaseModel):
    code: str
    message: str


class ProgressiveErrorResponse(BaseModel):
    status: Literal["error"] = "error"
    error: ProgressiveErrorDetail


class InputPatternResponse(BaseModel):
    status: SearchStatus
    request_id: str
    input_pattern: InputPattern | None = None
    search_context: SearchContext | None = None
    effective_search_options: SearchOptionRequest | None = None
    effective_search_options_hash: str | None = None
    warnings: list[WarningMessage] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)


class SearchResultsRequest(BaseModel):
    request_id: str
    input_pattern: InputPattern
    search_context: SearchContext
    search_options: SearchOptionRequest = Field(default_factory=SearchOptionRequest)


class SearchResultsResponse(BaseModel):
    status: SearchStatus
    request_id: str
    result_set: ResultSet | None = None
    warnings: list[WarningMessage] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)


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
    input_pattern: InputPattern | None = None
    search_context: SearchContext | None = None
    result_set: ResultSet | None = None
