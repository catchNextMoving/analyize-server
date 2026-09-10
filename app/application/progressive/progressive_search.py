from collections.abc import Callable

from pydantic import BaseModel, ValidationError

from app.core.idempotency import (
    AccountTierCheck,
    IdempotencyCompletionLost,
    IdempotencyCoordinator,
    IdempotencyStore,
    IdempotencyStoreUnavailable,
)
from app.core.monitoring import record_idempotency
from app.shared.enums import SearchStatus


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
        request_id: str,
        account_tier: str,
        idempotency_key: str,
        stage: str,
        payload_hash: str,
        image_hash: str | None,
        operation: Callable[[], BaseModel],
        response_model: type[BaseModel],
    ) -> str:
        if self.store is None:
            record_idempotency(stage, "store_unavailable")
            raise IdempotencyStoreUnavailable(
                "search idempotency Redis is not configured"
            )

        try:
            tier_result = self.store.check_account_tier(
                request_id, account_tier, initialize=stage == "input-pattern"
            )
            if tier_result == AccountTierCheck.MISMATCH:
                raise ProgressiveSearchContractError(
                    "ACCOUNT_TIER_MISMATCH",
                    "account_tier must match the tier saved for this request_id.",
                )
            if tier_result == AccountTierCheck.MISSING:
                raise ProgressiveSearchContractError(
                    "ACCOUNT_TIER_CONTEXT_MISSING",
                    "Account tier context expired or is missing; start a new input-pattern request.",
                )
            if tier_result != AccountTierCheck.MATCH:
                raise IdempotencyStoreUnavailable("invalid account tier check result")
            execution = IdempotencyCoordinator(self.store).execute(
                idempotency_key=idempotency_key,
                stage=stage,
                payload_hash=payload_hash,
                image_hash=image_hash,
                operation=operation,
                serialize=serialize_progressive_response,
                cacheable=is_cacheable_progressive_response,
            )
        except IdempotencyStoreUnavailable:
            record_idempotency(stage, "store_unavailable")
            raise
        except IdempotencyCompletionLost:
            record_idempotency(stage, "completion_lost")
            raise
        if execution.response_json is None:
            raise IdempotencyStoreUnavailable(
                "idempotency execution returned no serialized response"
            )
        return validate_progressive_response_json(
            execution.response_json,
            response_model,
        )


def serialize_progressive_response(response: BaseModel) -> str:
    return response.model_dump_json(by_alias=True)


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
