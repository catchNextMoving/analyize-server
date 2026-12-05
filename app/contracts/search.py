from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.candle_features.models import (
    FEATURE_VERSION,
    PER_CANDLE_FEATURE_COUNT,
    SUPPORTED_WINDOW_SIZES,
)
from app.candle_features.observed_slots import supported_observations
from app.shared.enums import (
    AccountTier,
    AssetScope,
    CandleInterval,
    DistanceMetric,
    ExtractionMethod,
    InstrumentTypeScope,
    MissingFieldCode,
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
from app.shared.limits import DEFAULT_RESULT_LIMIT, ResultLimit


class ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        allow_inf_nan=False,
    )


RequestId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
SearchPipelineVersion = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_lower=True,
        min_length=1,
        max_length=80,
        pattern=r"^[a-z0-9][a-z0-9._-]{0,79}$",
    ),
]


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must include a timezone offset")
    return value.astimezone(timezone.utc)


class DateRange(ContractModel):
    start_time: datetime
    end_time: datetime

    _normalize_datetimes = field_validator("start_time", "end_time")(_aware_utc)

    @model_validator(mode="after")
    def validate_order(self) -> DateRange:
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be later than start_time")
        return self


class SearchFilters(ContractModel):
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

    _normalize_datetimes = field_validator("start_time_from", "end_time_to")(
        lambda value: _aware_utc(value) if value is not None else None
    )

    @model_validator(mode="after")
    def validate_order(self) -> SearchFilters:
        if (
            self.start_time_from is not None
            and self.end_time_to is not None
            and self.end_time_to <= self.start_time_from
        ):
            raise ValueError("end_time_to must be later than start_time_from")
        return self


class RerankWeights(ContractModel):
    price_shape: float = Field(default=0.3, ge=0)
    candle_shape: float = Field(default=0.3, ge=0)
    wick: float = Field(default=0.2, ge=0)
    volume_pattern: float = Field(default=0.15, ge=0)
    volatility: float = Field(default=0.05, ge=0)

    @model_validator(mode="after")
    def validate_positive_total(self) -> RerankWeights:
        if not any(
            value > 0
            for value in (
                self.price_shape,
                self.candle_shape,
                self.wick,
                self.volume_pattern,
                self.volatility,
            )
        ):
            raise ValueError("at least one rerank weight must be greater than zero")
        return self


class SearchOptionRequest(ContractModel):
    search_profile: SearchProfile | None = None
    distance_metric: DistanceMetric = DistanceMetric.L2
    top_k: ResultLimit = DEFAULT_RESULT_LIMIT
    filters: SearchFilters = Field(default_factory=SearchFilters)
    rerank_weights: RerankWeights = Field(default_factory=RerankWeights)


class EffectiveSearchOptionRequest(SearchOptionRequest):
    window_size: int

    @field_validator("window_size")
    @classmethod
    def validate_window_size(cls, value: int) -> int:
        if value not in SUPPORTED_WINDOW_SIZES:
            raise ValueError(f"window_size must be one of {SUPPORTED_WINDOW_SIZES}")
        return value


class AnalysisSearchRequest(ContractModel):
    request_id: RequestId
    search_pipeline_version: SearchPipelineVersion = "v1"
    account_tier: AccountTier = AccountTier.FREE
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


class WarningMessage(ContractModel):
    code: WarningCode
    message: str | None = None


class QuerySummary(ContractModel):
    symbol: str | None = None
    interval: CandleInterval | None = None
    range_start: datetime | None = None
    range_end: datetime | None = None
    detected_candle_count: int
    search_profile: SearchProfile
    window_size: int
    distance_metric: DistanceMetric
    feature_version: str = FEATURE_VERSION


class ResultWindow(ContractModel):
    search_profile: SearchProfile
    window_size: int


class ResultScores(ContractModel):
    total: float = Field(ge=0, le=1)
    price_shape: float = Field(ge=0, le=1)
    candle_shape: float = Field(ge=0, le=1)
    wick: float = Field(ge=0, le=1)
    volatility: float = Field(ge=0, le=1)
    volume_pattern: float = Field(ge=0, le=1)


class ResultMetadata(ContractModel):
    market_type: str | None = None
    price_change_pct: float | None = None
    volatility: float | None = None
    avg_quote_volume: float | None = None
    max_quote_volume: float | None = None
    total_quote_volume: float | None = None
    volume_spike_ratio: float | None = None
    volume_trend_slope: float | None = None
    feature_version: str = FEATURE_VERSION


class SearchResult(ContractModel):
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


class PatternPoint(ContractModel):
    x: int
    y: float


class InputPattern(ContractModel):
    asset_class: str = Field(
        serialization_alias="assetClass", validation_alias="assetClass"
    )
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
    point_count: int = Field(
        serialization_alias="pointCount", validation_alias="pointCount", ge=0
    )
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


class SourceChart(ContractModel):
    source_type: str = Field(
        default="image", serialization_alias="sourceType", validation_alias="sourceType"
    )
    asset_class: str = Field(
        default="unknown",
        serialization_alias="assetClass",
        validation_alias="assetClass",
    )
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


ImagePriceTrace = Annotated[
    tuple[Annotated[float, Field(ge=0, le=1)], ...],
    Field(min_length=12, max_length=512),
]


class SearchContext(ContractModel):
    image_price_mask: (
        Annotated[tuple[StrictBool, ...], Field(min_length=16, max_length=512)] | None
    ) = Field(
        default=None, alias="imagePriceMask", exclude_if=lambda value: value is None
    )
    image_price_channels: (
        tuple[ImagePriceTrace, ImagePriceTrace, ImagePriceTrace, ImagePriceTrace] | None
    ) = Field(
        default=None, alias="imagePriceChannels", exclude_if=lambda value: value is None
    )
    search_pipeline_version: SearchPipelineVersion = Field(
        default="v1",
        serialization_alias="searchPipelineVersion",
        validation_alias="searchPipelineVersion",
    )
    request_id: RequestId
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
    range_start: datetime | None = Field(
        default=None, serialization_alias="rangeStart", validation_alias="rangeStart"
    )
    range_end: datetime | None = Field(
        default=None, serialization_alias="rangeEnd", validation_alias="rangeEnd"
    )
    query_source: QuerySourceType = Field(
        serialization_alias="querySource", validation_alias="querySource"
    )
    search_profile: SearchProfile = Field(
        serialization_alias="searchProfile", validation_alias="searchProfile"
    )
    window_size: int = Field(
        serialization_alias="windowSize", validation_alias="windowSize"
    )
    distance_metric: DistanceMetric = Field(
        serialization_alias="distanceMetric", validation_alias="distanceMetric"
    )
    feature_version: str = Field(
        serialization_alias="featureVersion", validation_alias="featureVersion"
    )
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
    feature_vector: list[float] = Field(
        serialization_alias="featureVector", validation_alias="featureVector"
    )
    source_chart: SourceChart | None = Field(
        default=None,
        serialization_alias="sourceChart",
        validation_alias="sourceChart",
    )

    _normalize_datetimes = field_validator("range_start", "range_end")(
        lambda value: _aware_utc(value) if value is not None else None
    )

    @model_validator(mode="after")
    def validate_feature_contract(self) -> SearchContext:
        prices = self.image_price_channels
        mask = self.image_price_mask
        if mask is not None and (
            prices is None or not supported_observations(mask) or sum(mask) != len(prices[0])
        ): raise ValueError("invalid observed image slots")  # fmt: skip # noqa: E701
        if prices is not None:
            if (
                self.query_source != QuerySourceType.IMAGE_EXTRACTED
                or self.search_pipeline_version != "v2"
                or any(len(column) != len(prices[0]) for column in prices)
            ):
                raise ValueError("invalid measured image price dimensions or source")
            if any(
                not (low <= min(opening, closing) <= max(opening, closing) <= high)
                for opening, high, low, closing in zip(*prices, strict=True)
            ):
                raise ValueError("invalid measured image candle")
        if self.window_size not in SUPPORTED_WINDOW_SIZES:
            raise ValueError(f"window_size must be one of {SUPPORTED_WINDOW_SIZES}")
        expected_dimension = self.window_size * PER_CANDLE_FEATURE_COUNT
        if len(self.feature_vector) != expected_dimension:
            raise ValueError(
                f"featureVector length must be {expected_dimension} for windowSize={self.window_size}"
            )
        if (
            self.range_start is not None
            and self.range_end is not None
            and self.range_end <= self.range_start
        ):
            raise ValueError("rangeEnd must be later than rangeStart")
        return self


class CandidateListing(ContractModel):
    listing_id: str = Field(
        serialization_alias="listingId", validation_alias="listingId"
    )
    symbol: str
    display_name: str = Field(
        serialization_alias="displayName", validation_alias="displayName"
    )
    asset_class: str = Field(
        serialization_alias="assetClass", validation_alias="assetClass"
    )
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


class ChartTarget(ContractModel):
    listing_id: str = Field(
        serialization_alias="listingId", validation_alias="listingId"
    )
    timeframe: str
    start_time: int = Field(
        serialization_alias="startTime", validation_alias="startTime"
    )
    end_time: int = Field(serialization_alias="endTime", validation_alias="endTime")
    highlight_start_time: int = Field(
        serialization_alias="highlightStartTime",
        validation_alias="highlightStartTime",
    )
    highlight_end_time: int = Field(
        serialization_alias="highlightEndTime",
        validation_alias="highlightEndTime",
    )


class ResultTimeWindow(ContractModel):
    start_time: int = Field(
        serialization_alias="startTime", validation_alias="startTime"
    )
    end_time: int = Field(serialization_alias="endTime", validation_alias="endTime")


class ProgressiveSearchResult(ContractModel):
    rank: int = Field(ge=1)
    similarity_score: float = Field(
        serialization_alias="similarityScore",
        validation_alias="similarityScore",
        ge=0,
        le=1,
    )
    candidate_listing: CandidateListing = Field(
        serialization_alias="candidateListing",
        validation_alias="candidateListing",
    )
    chart_target: ChartTarget = Field(
        serialization_alias="chartTarget", validation_alias="chartTarget"
    )
    window: ResultTimeWindow


class ResultSet(ContractModel):
    status: ResultSetStatus
    result_count: int = Field(
        serialization_alias="resultCount", validation_alias="resultCount", ge=0
    )
    chart_preview_limit: int = Field(
        default=4,
        serialization_alias="chartPreviewLimit",
        validation_alias="chartPreviewLimit",
        ge=0,
    )
    results: list[ProgressiveSearchResult] = Field(default_factory=list)


class ProgressiveErrorDetail(ContractModel):
    code: str
    message: str


class ProgressiveErrorResponse(ContractModel):
    status: Literal["error"] = "error"
    error: ProgressiveErrorDetail


class InputPatternResponse(ContractModel):
    status: SearchStatus
    request_id: RequestId
    input_pattern: InputPattern | None = None
    search_context: SearchContext | None = None
    effective_search_options: EffectiveSearchOptionRequest | None = None
    effective_search_options_hash: str | None = None
    warnings: list[WarningMessage] = Field(default_factory=list)
    missing_fields: list[MissingFieldCode] = Field(default_factory=list)


class SearchResultsRequest(ContractModel):
    request_id: RequestId
    search_pipeline_version: SearchPipelineVersion = "v1"
    account_tier: AccountTier = AccountTier.FREE
    input_pattern: InputPattern
    search_context: SearchContext
    search_options: EffectiveSearchOptionRequest


class SearchResultsResponse(ContractModel):
    status: SearchStatus
    request_id: RequestId
    result_set: ResultSet | None = None
    warnings: list[WarningMessage] = Field(default_factory=list)
    missing_fields: list[MissingFieldCode] = Field(default_factory=list)


class AnalysisSearchResponse(ContractModel):
    status: SearchStatus
    request_id: RequestId
    search_profile: SearchProfile | None = None
    query_source: QuerySourceType | None = None
    query: QuerySummary | None = None
    search_options: EffectiveSearchOptionRequest | SearchOptionRequest | None = None
    warnings: list[WarningMessage] = Field(default_factory=list)
    missing_fields: list[MissingFieldCode] = Field(default_factory=list)
    results: list[SearchResult] = Field(default_factory=list)
    input_pattern: InputPattern | None = None
    search_context: SearchContext | None = None
    result_set: ResultSet | None = None
