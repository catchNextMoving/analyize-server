"""Resolve request-scoped search pipeline defaults."""

from app.contracts.search import AnalysisSearchRequest, RerankWeights

V2_DEFAULT_RERANK_WEIGHTS = {
    "price_shape": 0.50,
    "candle_shape": 0.07,
    "wick": 0.07,
    "volume_pattern": 0.30,
    "volatility": 0.06,
}


def resolve_pipeline_defaults(request: AnalysisSearchRequest) -> AnalysisSearchRequest:
    """Apply V2 defaults only to weight fields omitted by the caller.

    The public request model keeps the legacy V1 defaults so a missing pipeline
    version remains fully backward compatible. Explicit values, including zero,
    are never replaced.
    """

    if request.search_pipeline_version == "v1":
        return request

    weights = request.search_options.rerank_weights
    values = weights.model_dump(mode="python")
    for name, value in V2_DEFAULT_RERANK_WEIGHTS.items():
        if name not in weights.model_fields_set:
            values[name] = value

    effective_weights = RerankWeights(**values)
    object.__setattr__(
        effective_weights,
        "__pydantic_fields_set__",
        weights.model_fields_set.copy(),
    )
    options = request.search_options.model_copy(
        update={"rerank_weights": effective_weights}
    )
    object.__setattr__(
        options,
        "__pydantic_fields_set__",
        request.search_options.model_fields_set.copy(),
    )
    return request.model_copy(update={"search_options": options})
