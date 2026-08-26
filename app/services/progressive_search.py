from collections.abc import Callable

from pydantic import BaseModel, ValidationError

from app.core.canonical import canonical_json_hash
from app.core.idempotency import IdempotencyCoordinator, IdempotencyStore, IdempotencyStoreUnavailable
from app.domain.enums import SearchStatus
from app.domain.models import CONTEXT_SCHEMA_VERSION, FEATURE_VERSION
from app.schemas.analysis import InputPatternResponse, SearchResultsRequest


class ProgressiveSearchContractError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ProgressiveResponseValidationError(RuntimeError):
    pass


class ProgressiveSearchExecutor:
    def __init__(self, store: IdempotencyStore | None) -> None:
        self.store = store

    def execute(
        self,
        *,
        idempotency_key: str | None,
        stage: str,
        payload_hash: str,
        image_hash: str | None,
        operation: Callable[[], BaseModel],
        response_model: type[BaseModel],
        include_v2_fields: bool,
    ) -> str:
        def serialize(value: BaseModel) -> str:
            return serialize_progressive_response(value, include_v2_fields)
        if idempotency_key is None:
            return validate_progressive_response_json(
                serialize(operation()),
                response_model,
            )
        if self.store is None:
            raise IdempotencyStoreUnavailable("search idempotency Redis is not configured")

        execution = IdempotencyCoordinator(self.store).execute(
            idempotency_key=idempotency_key,
            stage=stage,
            payload_hash=payload_hash,
            image_hash=image_hash,
            operation=operation,
            serialize=serialize,
            cacheable=is_cacheable_progressive_response,
        )
        if execution.response_json is None:
            raise IdempotencyStoreUnavailable("idempotency execution returned no serialized response")
        return validate_progressive_response_json(
            execution.response_json,
            response_model,
        )


def validate_results_contract(request: SearchResultsRequest, enabled: bool) -> None:
    if not enabled:
        return
    context = request.search_context
    if context.feature_version != FEATURE_VERSION:
        raise ProgressiveSearchContractError(
            "FEATURE_VERSION_MISMATCH",
            f"Unsupported feature version: expected={FEATURE_VERSION}, actual={context.feature_version}",
        )
    if context.context_schema_version != CONTEXT_SCHEMA_VERSION:
        raise ProgressiveSearchContractError(
            "CONTEXT_SCHEMA_VERSION_MISMATCH",
            (
                "Unsupported context schema version: "
                f"expected={CONTEXT_SCHEMA_VERSION}, actual={context.context_schema_version}"
            ),
        )
    actual_hash = canonical_json_hash(request.search_options.model_dump(mode="json", by_alias=True))
    if not context.effective_search_options_hash or context.effective_search_options_hash != actual_hash:
        raise ProgressiveSearchContractError(
            "SEARCH_OPTIONS_MISMATCH",
            "search_options do not match the effective options stored in search_context.",
        )


def serialize_progressive_response(response: BaseModel, include_v2_fields: bool) -> str:
    exclude = None
    if isinstance(response, InputPatternResponse) and not include_v2_fields:
        exclude = {
            "effective_search_options": True,
            "effective_search_options_hash": True,
            "search_context": {"context_schema_version", "effective_search_options_hash"},
        }
    return response.model_dump_json(by_alias=True, exclude=exclude)


def validate_progressive_response_json(
    response_json: str,
    response_model: type[BaseModel],
) -> str:
    try:
        response_model.model_validate_json(response_json)
    except ValidationError as exc:
        raise ProgressiveResponseValidationError(
            f"invalid serialized {response_model.__name__} contract"
        ) from exc
    return response_json


def is_cacheable_progressive_response(response: BaseModel) -> bool:
    return getattr(response, "status", None) in {
        SearchStatus.OK,
        SearchStatus.NOT_FOUND,
        SearchStatus.NEEDS_CLARIFICATION,
        SearchStatus.INVALID_REQUEST,
    }
