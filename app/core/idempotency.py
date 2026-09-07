from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Generic, Protocol, TypeVar

from app.core.monitoring import record_idempotency

R = TypeVar("R")


class AccountTierCheck(StrEnum):
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    MISSING = "MISSING"


class ClaimDecision(StrEnum):
    ACQUIRED = "ACQUIRED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    KEY_REUSED = "KEY_REUSED"


@dataclass(frozen=True)
class IdempotencyClaim:
    decision: ClaimDecision
    redis_key: str
    execution_token: str | None = None
    response_json: str | None = None


class IdempotencyStoreUnavailable(RuntimeError):
    pass


class IdempotencyRequestInProgress(RuntimeError):
    pass


class IdempotencyKeyReused(RuntimeError):
    pass


class IdempotencyCompletionLost(RuntimeError):
    pass


class IdempotencyStore(Protocol):
    def check_account_tier(
        self, request_id: str, account_tier: str, *, initialize: bool
    ) -> AccountTierCheck: ...

    def claim(
        self,
        *,
        idempotency_key: str,
        stage: str,
        payload_hash: str,
        image_hash: str | None = None,
    ) -> IdempotencyClaim: ...

    def complete(self, claim: IdempotencyClaim, response_json: str) -> None: ...

    def release(self, claim: IdempotencyClaim) -> None: ...


@dataclass(frozen=True)
class IdempotentExecution(Generic[R]):
    value: R | None = None
    response_json: str | None = None
    reused: bool = False


class IdempotencyCoordinator:
    def __init__(self, store: IdempotencyStore) -> None:
        self.store = store

    def execute(
        self,
        *,
        idempotency_key: str,
        stage: str,
        payload_hash: str,
        operation: Callable[[], R],
        serialize: Callable[[R], str],
        cacheable: Callable[[R], bool],
        image_hash: str | None = None,
    ) -> IdempotentExecution[R]:
        claim = self.store.claim(
            idempotency_key=idempotency_key,
            stage=stage,
            payload_hash=payload_hash,
            image_hash=image_hash,
        )
        record_idempotency(stage, claim.decision.value.lower())
        if claim.decision == ClaimDecision.IN_PROGRESS:
            raise IdempotencyRequestInProgress
        if claim.decision == ClaimDecision.KEY_REUSED:
            raise IdempotencyKeyReused
        if claim.decision == ClaimDecision.COMPLETED:
            return IdempotentExecution(response_json=claim.response_json, reused=True)

        try:
            value = operation()
            response_json = serialize(value)
            if cacheable(value):
                self.store.complete(claim, response_json)
            else:
                self.store.release(claim)
            return IdempotentExecution(value=value, response_json=response_json)
        except IdempotencyStoreUnavailable, IdempotencyCompletionLost:
            raise
        except Exception:
            try:
                self.store.release(claim)
            except IdempotencyStoreUnavailable:
                pass
            raise
