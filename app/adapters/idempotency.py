import logging
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any, Protocol
from uuid import uuid4

from app.candle_features.models import FEATURE_VERSION
from app.contracts.versions import CONTEXT_SCHEMA_VERSION
from app.core.canonical import canonical_json
from app.core.deadline import current_request_id
from app.core.idempotency import (
    AccountTierCheck,
    ClaimDecision,
    IdempotencyClaim,
    IdempotencyCompletionLost,
    IdempotencyStoreUnavailable,
)

_IDEMPOTENCY_EXECUTION_VERSION = "image-metadata-v1"


logger = logging.getLogger(__name__)


class RedisScriptClient(Protocol):
    def eval(self, script: str, key_count: int, key: str, *args: str) -> Any: ...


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


ACCOUNT_TIER_SCRIPT = """
local tier = redis.call('GET', KEYS[1])
if not tier then
    if ARGV[2] ~= '1' then return 'MISSING' end
    redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[3])
    return 'MATCH'
end
if tier ~= 'FREE' and tier ~= 'PAID' then return 'INVALID' end
if tier ~= ARGV[1] then return 'MISMATCH' end
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 'MATCH'
"""


class RedisIdempotencyStore:
    def __init__(
        self,
        client: RedisScriptClient,
        *,
        key_prefix: str,
        in_progress_ttl_seconds: int,
        completed_ttl_seconds: int,
    ) -> None:
        self.client = client
        self.key_prefix = key_prefix.rstrip(":")
        self.in_progress_ttl_seconds = in_progress_ttl_seconds
        self.completed_ttl_seconds = completed_ttl_seconds

    def account_tier_key(self, request_id: str) -> str:
        # Shared across stages/processes; no account data or raw IDs in the key.
        digest = sha256(request_id.encode("utf-8")).hexdigest()
        return (
            f"{self.key_prefix}:account-tier:{_IDEMPOTENCY_EXECUTION_VERSION}:{digest}"
        )

    def check_account_tier(
        self, request_id: str, account_tier: str, *, initialize: bool
    ) -> AccountTierCheck:
        result = _text(
            self._eval(
                ACCOUNT_TIER_SCRIPT,
                self.account_tier_key(request_id),
                account_tier,
                "1" if initialize else "0",
                str(self.completed_ttl_seconds + self.in_progress_ttl_seconds),
            )
        )
        try:
            return AccountTierCheck(result)
        except ValueError as exc:
            raise IdempotencyStoreUnavailable("invalid account tier binding") from exc

    def claim(
        self,
        *,
        idempotency_key: str,
        stage: str,
        payload_hash: str,
        image_hash: str | None = None,
    ) -> IdempotencyClaim:
        redis_key = self.redis_key(idempotency_key, stage)
        execution_token = str(uuid4())
        record = {
            "status": "IN_PROGRESS",
            "payload_hash": payload_hash,
            "image_hash": image_hash,
            "execution_token": execution_token,
            "stage": stage,
            "feature_version": FEATURE_VERSION,
            "execution_version": _IDEMPOTENCY_EXECUTION_VERSION,
            "context_schema_version": CONTEXT_SCHEMA_VERSION,
            "created_at": _utc_now(),
            "completed_at": None,
            "response_json": None,
        }
        result = self._eval(
            CLAIM_SCRIPT,
            redis_key,
            payload_hash,
            canonical_json(record),
            str(self.in_progress_ttl_seconds),
        )
        values = (
            [_text(value) for value in result]
            if isinstance(result, (list, tuple))
            else [_text(result)]
        )
        decision = values[0]
        if decision == ClaimDecision.ACQUIRED:
            return IdempotencyClaim(
                ClaimDecision.ACQUIRED, redis_key, execution_token=execution_token
            )
        if decision == ClaimDecision.IN_PROGRESS:
            return IdempotencyClaim(ClaimDecision.IN_PROGRESS, redis_key)
        if decision == ClaimDecision.KEY_REUSED:
            return IdempotencyClaim(ClaimDecision.KEY_REUSED, redis_key)
        if decision == ClaimDecision.COMPLETED and len(values) == 2:
            return IdempotencyClaim(
                ClaimDecision.COMPLETED, redis_key, response_json=values[1]
            )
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
            raise IdempotencyCompletionLost(
                f"could not complete idempotency claim: {result}"
            )

    def release(self, claim: IdempotencyClaim) -> None:
        if claim.execution_token:
            self._eval(RELEASE_SCRIPT, claim.redis_key, claim.execution_token)

    def redis_key(self, idempotency_key: str, stage: str) -> str:
        key_digest = sha256(idempotency_key.encode("utf-8")).hexdigest()
        return ":".join(
            (
                self.key_prefix,
                stage,
                FEATURE_VERSION,
                CONTEXT_SCHEMA_VERSION,
                _IDEMPOTENCY_EXECUTION_VERSION,
                key_digest,
            )
        )

    def _eval(self, script: str, key: str, *args: str) -> Any:
        try:
            return self.client.eval(script, 1, key, *args)
        except IdempotencyCompletionLost:
            raise
        except Exception as exc:
            logger.warning(
                "search idempotency Redis operation failed",
                extra={
                    "request_id": current_request_id(),
                    "failure_stage": "redis_idempotency",
                    "error_type": type(exc).__name__,
                },
            )
            raise IdempotencyStoreUnavailable(
                "search idempotency Redis operation failed"
            ) from exc


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)
