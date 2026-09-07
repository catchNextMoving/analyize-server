"""Shared Redis test doubles for idempotency, account policy and monitoring."""

import json
from threading import Lock

from app.repositories.idempotency import (
    ACCOUNT_TIER_SCRIPT,
    CLAIM_SCRIPT,
    COMPLETE_SCRIPT,
    RELEASE_SCRIPT,
    RedisIdempotencyStore,
    RedisScriptClient,
)


class FakeRedisClient:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.lock = Lock()
        self.fail_claim = False
        self.fail_complete = False

    def eval(self, script: str, _key_count: int, key: str, *args: str):
        with self.lock:
            if script == ACCOUNT_TIER_SCRIPT:
                if self.fail_claim:
                    raise ConnectionError("Redis unavailable")
                tier, initialize, _ttl = args
                stored = self.values.get(key)
                if stored is None:
                    if initialize != "1":
                        return "MISSING"
                    self.values[key] = tier
                    return "MATCH"
                if stored not in {"FREE", "PAID"}:
                    return "INVALID"
                return "MATCH" if stored == tier else "MISMATCH"
            if script == CLAIM_SCRIPT:
                if self.fail_claim:
                    raise ConnectionError("Redis unavailable")
                payload_hash, record_json, _ttl = args
                raw = self.values.get(key)
                if raw is None:
                    self.values[key] = record_json
                    return ["ACQUIRED"]
                record = json.loads(raw)
                if record["payload_hash"] != payload_hash:
                    return ["KEY_REUSED"]
                if record["status"] == "COMPLETED":
                    return ["COMPLETED", record["response_json"]]
                return ["IN_PROGRESS"]
            if script == COMPLETE_SCRIPT:
                if self.fail_complete:
                    raise ConnectionError("Redis write failed")
                token, completed_at, response_json, _ttl = args
                record = json.loads(self.values[key])
                if record["execution_token"] != token:
                    return "TOKEN_MISMATCH"
                record.update(
                    status="COMPLETED",
                    completed_at=completed_at,
                    response_json=response_json,
                )
                self.values[key] = json.dumps(record)
                return "COMPLETED"
            if script == RELEASE_SCRIPT:
                token = args[0]
                raw = self.values.get(key)
                if raw is None:
                    return "MISSING"
                record = json.loads(raw)
                if (
                    record["status"] == "IN_PROGRESS"
                    and record["execution_token"] == token
                ):
                    del self.values[key]
                    return "RELEASED"
                return "NOT_OWNER"
            raise AssertionError("unexpected Redis script")

    def close(self) -> None:
        pass


def make_idempotency_store(
    client: RedisScriptClient | None = None,
) -> RedisIdempotencyStore:
    return RedisIdempotencyStore(
        client if client is not None else FakeRedisClient(),
        key_prefix="test:chart-search:idempotency",
        in_progress_ttl_seconds=60,
        completed_ttl_seconds=3600,
    )
