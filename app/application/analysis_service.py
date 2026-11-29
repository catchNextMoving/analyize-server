from collections.abc import Callable, Mapping

from app.application.progressive.checkpoint import SearchCheckpointBuilder
from app.application.progressive.progressive_contract import (
    ProgressiveContractValidator,
)
from app.application.progressive.restoration import (
    QueryCandleLoader,
    feature_from_progressive_request,
    progressive_interval,
)
from app.application.request import RequestResolutionFailure, SearchRequestResolver
from app.application.responses import SearchResponseMapper
from app.application.search_mapping import ranking_weights
from app.application.search_options import integrated_search_options as _search_options
from app.application.search_options import (
    progressive_scope_missing_fields as _progressive_scope_missing_fields,
)
from app.application.search_options import (
    progressive_search_options as _progressive_search_options,
)
from app.application.source_exclusion import exclude_source_window
from app.contracts.search import (
    AnalysisSearchRequest,
    AnalysisSearchResponse,
    InputPatternResponse,
    SearchResultsRequest,
    SearchResultsResponse,
    WarningMessage,
)
from app.core.monitoring import observed_search
from app.query_preparation.models import PreparationFailure
from app.query_preparation.preparation import QueryPreparationService
from app.shared.enums import CandleInterval, SearchStatus, WarningCode
from app.similarity_search.engine_registry import SearchEngineNotRegisteredError
from app.similarity_search.execution import SearchExecutionService


class AnalysisService:
    def __init__(
        self,
        *,
        request_resolver: SearchRequestResolver,
        query_preparation: QueryPreparationService,
        search_execution: SearchExecutionService,
        response_mapper: SearchResponseMapper,
        checkpoint_builder: SearchCheckpointBuilder,
        query_candle_loader: QueryCandleLoader,
        contract_validator: ProgressiveContractValidator,
        request_policies: Mapping[
            str, Callable[[AnalysisSearchRequest], AnalysisSearchRequest]
        ]
        | None = None,
        development_adapters: bool = False,
    ) -> None:
        self.request_resolver = request_resolver
        self.query_preparation = query_preparation
        self.search_execution = search_execution
        self.response_mapper = response_mapper
        self.checkpoint_builder = checkpoint_builder
        self.query_candle_loader = query_candle_loader
        self.contract_validator = contract_validator
        self.request_policies = dict(request_policies or {})
        self.development_adapters = development_adapters

    def _prepare_request(self, request: AnalysisSearchRequest) -> AnalysisSearchRequest:
        self.search_execution.registry.require(request.search_pipeline_version)
        policy = self.request_policies.get(request.search_pipeline_version)
        return policy(request) if policy is not None else request

    @observed_search("integrated")
    def search(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> AnalysisSearchResponse:
        try: request = self._prepare_request(request)  # fmt: skip # noqa: E701
        except SearchEngineNotRegisteredError as exc:
            return self.response_mapper.request_failure(
                _unknown_engine_failure(request, exc)
            )
        resolved = self.request_resolver.resolve(
            request=request,
            image_bytes=image_bytes,
            image_filename=image_filename,
        )
        if isinstance(resolved, RequestResolutionFailure):
            return self.response_mapper.request_failure(resolved)
        request = resolved.request
        metadata = resolved.metadata
        market_symbol = resolved.market_symbol

        prepared = self.query_preparation.prepare(
            metadata=metadata,
            market_symbol=market_symbol,
            image_bytes=image_bytes,
        )
        if isinstance(prepared, PreparationFailure):
            return self.response_mapper.preparation_failure(
                request=request,
                metadata=metadata,
                failure=prepared,
            )
        input_pattern, search_context = self.checkpoint_builder.build_payload(
            prepared=prepared,
            request=request,
            metadata=metadata,
            market_symbol=market_symbol,
        )

        options = exclude_source_window(
            _search_options(request, metadata), search_context
        )

        execution = self.search_execution.execute(
            query_feature=prepared.feature,
            query_candle_loader=lambda: prepared.candles,
            interval=metadata.interval or CandleInterval.ONE_HOUR,
            options=options,
            rerank_weights=ranking_weights(request.search_options.rerank_weights),
            query_source=prepared.source,
            pipeline_version=request.search_pipeline_version,
        )

        return self.response_mapper.integrated_response(
            request=request,
            prepared=prepared,
            metadata=metadata,
            execution=execution,
            input_pattern=input_pattern,
            search_context=search_context,
            development_adapters=self.development_adapters,
        )

    @observed_search("input-pattern")
    def extract_input_pattern(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> InputPatternResponse:
        try: request = self._prepare_request(request)  # fmt: skip # noqa: E701
        except SearchEngineNotRegisteredError as exc:
            return self.response_mapper.input_pattern_failure(
                self.response_mapper.request_failure(
                    _unknown_engine_failure(request, exc)
                )
            )
        resolved = self.request_resolver.resolve(
            request=request,
            image_bytes=image_bytes,
            image_filename=image_filename,
        )
        if isinstance(resolved, RequestResolutionFailure):
            return self.response_mapper.input_pattern_failure(
                self.response_mapper.request_failure(resolved)
            )
        request = resolved.request
        metadata = resolved.metadata
        market_symbol = resolved.market_symbol

        prepared = self.query_preparation.prepare(
            metadata=metadata,
            market_symbol=market_symbol,
            image_bytes=image_bytes,
        )
        if isinstance(prepared, PreparationFailure):
            return self.response_mapper.input_pattern_failure(
                self.response_mapper.preparation_failure(
                    request=request,
                    metadata=metadata,
                    failure=prepared,
                )
            )

        checkpoint = self.checkpoint_builder.build(
            request=request,
            prepared=prepared,
            metadata=metadata,
            market_symbol=market_symbol,
        )
        return self.response_mapper.input_pattern_success(
            request=request,
            prepared=prepared,
            checkpoint=checkpoint,
        )

    @observed_search("results")
    def search_results(self, request: SearchResultsRequest) -> SearchResultsResponse:
        contract_validation = self.contract_validator.validate(request)
        contract_failure = contract_validation.domain_failure
        if contract_failure is not None:
            return self.response_mapper.progressive_contract_failure(
                request_id=request.request_id,
                violation=contract_failure,
            )

        assert request.search_options.search_profile is not None
        input_interval = progressive_interval(request)
        missing_fields = _progressive_scope_missing_fields(request, input_interval)
        if missing_fields:
            return self.response_mapper.missing_results_scope(
                request.request_id, missing_fields
            )

        query_feature = feature_from_progressive_request(request)
        options = exclude_source_window(
            _progressive_search_options(request, input_interval), request.search_context
        )
        execution = self.search_execution.execute(
            query_feature=query_feature,
            query_candle_loader=lambda: self.query_candle_loader.load(
                request.search_context,
                input_interval,
            ),
            interval=input_interval or CandleInterval.ONE_HOUR,
            options=options,
            rerank_weights=ranking_weights(request.search_options.rerank_weights),
            query_source=request.search_context.query_source,
            pipeline_version=request.search_pipeline_version,
        )
        return self.response_mapper.progressive_results_response(
            request=request,
            execution=execution,
            development_adapters=self.development_adapters,
        )


def _unknown_engine_failure(
    request: AnalysisSearchRequest,
    error: SearchEngineNotRegisteredError,
) -> RequestResolutionFailure:
    return RequestResolutionFailure(
        request=request,
        status=SearchStatus.INVALID_REQUEST,
        warnings=[
            WarningMessage(code=WarningCode.INVALID_SEARCH_OPTION, message=str(error))
        ],
    )
