from collections.abc import Callable

from pydantic import BaseModel, ValidationError

from app.core.idempotency import (
    IdempotencyCoordinator,
    IdempotencyStore,
    IdempotencyStoreUnavailable,
)
from app.domain.enums import SearchStatus
from app.schemas.analysis import InputPatternResponse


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
            raise IdempotencyStoreUnavailable(
                "search idempotency Redis is not configured"
            )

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
            raise IdempotencyStoreUnavailable(
                "idempotency execution returned no serialized response"
            )
        return validate_progressive_response_json(
            execution.response_json,
            response_model,
        )


def serialize_progressive_response(response: BaseModel, include_v2_fields: bool) -> str:
    exclude = None
    if isinstance(response, InputPatternResponse) and not include_v2_fields:
        exclude = {
            "effective_search_options": True,
            "effective_search_options_hash": True,
            "search_context": {
                "context_schema_version",
                "effective_search_options_hash",
            },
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
