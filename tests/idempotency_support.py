from uuid import uuid4

from app.core.idempotency import AccountTierCheck, ClaimDecision, IdempotencyClaim


class PassthroughIdempotencyStore:
    """Minimal store for API tests that do not exercise Redis behavior."""

    def check_account_tier(self, request_id, account_tier, *, initialize):
        return AccountTierCheck.MATCH

    def claim(
        self,
        *,
        idempotency_key: str,
        stage: str,
        payload_hash: str,
        image_hash: str | None = None,
    ) -> IdempotencyClaim:
        del stage, payload_hash, image_hash
        return IdempotencyClaim(
            decision=ClaimDecision.ACQUIRED,
            redis_key=idempotency_key,
            execution_token=uuid4().hex,
        )

    def complete(self, claim: IdempotencyClaim, response_json: str) -> None:
        del claim, response_json

    def release(self, claim: IdempotencyClaim) -> None:
        del claim


def install_passthrough_idempotency(app) -> None:
    app.state.search_idempotency_store = PassthroughIdempotencyStore()
