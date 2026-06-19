from datetime import datetime

from pydantic import BaseModel, Field

from app.domain.enums import CandleInterval, DistanceMetric, QuerySourceType, SearchStatus


class DateRange(BaseModel):
    start_time: datetime
    end_time: datetime


class SearchFilters(BaseModel):
    min_quote_volume: float | None = Field(default=None, ge=0)
    exclude_symbols: list[str] = Field(default_factory=list)


class RerankWeights(BaseModel):
    price_shape: float = Field(default=0.3, ge=0)
    candle_shape: float = Field(default=0.3, ge=0)
    wick: float = Field(default=0.2, ge=0)
    volume_pattern: float = Field(default=0.15, ge=0)
    volatility: float = Field(default=0.05, ge=0)


class SearchOptionRequest(BaseModel):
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


class DetectedMetadata(BaseModel):
    symbol: str | None = None
    interval: CandleInterval | None = None
    date_range: DateRange | None = None


class QueryFeatureSummary(BaseModel):
    source: QuerySourceType
    window_size: int
    dimension: int
    feature_version: str
    candle_count: int


class CandidateResult(BaseModel):
    candidate_id: str
    symbol: str
    interval: CandleInterval
    window_size: int
    start_time: datetime
    end_time: datetime
    vector_distance: float
    similarity_score: float = Field(ge=0, le=1)
    ranking_explanation: dict[str, float]


class AnalysisSearchResponse(BaseModel):
    status: SearchStatus
    request_id: str
    missing_fields: list[str] = Field(default_factory=list)
    detected_metadata: DetectedMetadata | None = None
    query_features: QueryFeatureSummary | None = None
    candidate_results: list[CandidateResult] = Field(default_factory=list)
    ranking_explanation: dict[str, float | str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
