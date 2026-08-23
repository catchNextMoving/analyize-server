from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from hashlib import sha256
import json
from typing import Any, Generic, TypeVar
from uuid import uuid4

from app.domain.models import CONTEXT_SCHEMA_VERSION, FEATURE_VERSION
from app.repositories.redis import RedisConnectionFactory


R = TypeVar("R")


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


CLAIM_SCRIPT = r"""
local raw = redis.call('GET', KEYS[1])
if not raw then
    local stored = redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3], 'NX')
    if stored then
        return {'ACQUIRED'}
    end
    raw = redis.call('GET', KEYS[1])
end
if not raw then
    return {'STORE_ERROR'}
end
local record = cjson.decode(raw)
if record['payload_hash'] ~= ARGV[1] then
    return {'KEY_REUSED'}
end
if record['status'] == 'COMPLETED' then
    return {'COMPLETED', record['response_json']}
end
return {'IN_PROGRESS'}
"""


COMPLETE_SCRIPT = r"""
local raw = redis.call('GET', KEYS[1])
if not raw then
    return 'MISSING'
end
local record = cjson.decode(raw)
if record['status'] ~= 'IN_PROGRESS' then
    return 'INVALID_STATE'
end
if record['execution_token'] ~= ARGV[1] then
    return 'TOKEN_MISMATCH'
end
record['status'] = 'COMPLETED'
record['completed_at'] = ARGV[2]
record['response_json'] = ARGV[3]
redis.call('SET', KEYS[1], cjson.encode(record), 'EX', ARGV[4])
return 'COMPLETED'
"""


RELEASE_SCRIPT = r"""
local raw = redis.call('GET', KEYS[1])
if not raw then
    return 'MISSING'
end
local record = cjson.decode(raw)
if record['status'] == 'IN_PROGRESS' and record['execution_token'] == ARGV[1] then
    redis.call('DEL', KEYS[1])
    return 'RELEASED'
end
return 'NOT_OWNER'
"""


class RedisIdempotencyStore:
    def __init__(
        self,
        connection_factory: RedisConnectionFactory,
        *,
        key_prefix: str,
        in_progress_ttl_seconds: int,
        completed_ttl_seconds: int,
    ) -> None:
        self.connection_factory = connection_factory
        self.key_prefix = key_prefix.rstrip(":")
        self.in_progress_ttl_seconds = in_progress_ttl_seconds
        self.completed_ttl_seconds = completed_ttl_seconds

    def claim(
        self,
        *,
        idempotency_key: str,
        stage: str,
        payload_hash: str,
        image_hash: str | None = None,
    ) -> IdempotencyClaim:
        redis_key = self._redis_key(idempotency_key, stage)
        execution_token = str(uuid4())
        record = {
            "status": "IN_PROGRESS",
            "payload_hash": payload_hash,
            "image_hash": image_hash,
            "execution_token": execution_token,
            "stage": stage,
            "feature_version": FEATURE_VERSION,
            "context_schema_version": CONTEXT_SCHEMA_VERSION,
            "created_at": _utc_now(),
            "completed_at": None,
            "response_json": None,
        }
        result = self._eval(
            CLAIM_SCRIPT,
            redis_key,
            payload_hash,
            _canonical_json(record),
            str(self.in_progress_ttl_seconds),
        )
        values = [_text(value) for value in result] if isinstance(result, (list, tuple)) else [_text(result)]
        decision = values[0]
        if decision == ClaimDecision.ACQUIRED:
            return IdempotencyClaim(ClaimDecision.ACQUIRED, redis_key, execution_token=execution_token)
        if decision == ClaimDecision.IN_PROGRESS:
            return IdempotencyClaim(ClaimDecision.IN_PROGRESS, redis_key)
        if decision == ClaimDecision.KEY_REUSED:
            return IdempotencyClaim(ClaimDecision.KEY_REUSED, redis_key)
        if decision == ClaimDecision.COMPLETED and len(values) == 2:
            return IdempotencyClaim(ClaimDecision.COMPLETED, redis_key, response_json=values[1])
        raise IdempotencyStoreUnavailable(f"unexpected Redis claim result: {values!r}")

    def complete(self, claim: IdempotencyClaim, response_json: str) -> None:
        if not claim.execution_token:
            raise IdempotencyCompletionLost("idempotency claim has no execution token")
        result = _text(
            self._eval(
                COMPLETE_SCRIPT,
                claim.redis_key,
                claim.execution_token,
                _utc_now(),
                response_json,
                str(self.completed_ttl_seconds),
            )
        )
        if result != "COMPLETED":
            raise IdempotencyCompletionLost(f"could not complete idempotency claim: {result}")

    def release(self, claim: IdempotencyClaim) -> None:
        if not claim.execution_token:
            return
        self._eval(RELEASE_SCRIPT, claim.redis_key, claim.execution_token)

    def _redis_key(self, idempotency_key: str, stage: str) -> str:
        key_digest = sha256(idempotency_key.encode("utf-8")).hexdigest()
        return ":".join(
            (
                self.key_prefix,
                stage,
                FEATURE_VERSION,
                CONTEXT_SCHEMA_VERSION,
                key_digest,
            )
        )

    def _eval(self, script: str, key: str, *args: str) -> Any:
        try:
            with self.connection_factory.connect() as client:
                return client.eval(script, 1, key, *args)
        except IdempotencyCompletionLost:
            raise
        except Exception as exc:
            raise IdempotencyStoreUnavailable("search idempotency Redis operation failed") from exc


@dataclass(frozen=True)
class IdempotentExecution(Generic[R]):
    value: R | None = None
    response_json: str | None = None
    reused: bool = False


class IdempotencyCoordinator:
    def __init__(self, store: RedisIdempotencyStore) -> None:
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
        except (IdempotencyStoreUnavailable, IdempotencyCompletionLost):
            raise
        except Exception:
            try:
                self.store.release(claim)
            except IdempotencyStoreUnavailable:
                pass
            raise


def canonical_json_hash(value: Any) -> str:
    return sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def canonical_payload_hash(payload: Any, *, image_bytes: bytes | None = None) -> tuple[str, str | None]:
    image_hash = sha256(image_bytes).hexdigest() if image_bytes is not None else None
    normalized = {"payload": payload, "image_sha256": image_hash}
    return sha256(_canonical_json(normalized).encode("utf-8")).hexdigest(), image_hash


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)
