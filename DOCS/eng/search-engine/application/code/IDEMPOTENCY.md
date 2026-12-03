# Idempotency Implementation

[Documentation map](../../INDEX.md) · [End-to-end flow](../../PIPELINE.md)

Both progressive endpoints use `Idempotency-Key` for technical retries of the same `request_id`. The physical Redis key consists of the configured key prefix, stage, current feature/context versions, the search-execution version (`image-metadata-v1`), and the SHA-256 of `Idempotency-Key`. The execution version changes when completed responses from an older analysis pipeline must not be reused. The canonical payload hash and `/input-pattern` image-bytes hash are stored in the Redis value. The payload hash is intentionally not part of the physical key so a different payload under the same key can be reported as `IDEMPOTENCY_KEY_REUSED`.

- The first request atomically claims `IN_PROGRESS` through a Lua script before OpenAI or search work starts.
- A concurrent request with the same key and payload receives HTTP 409 `REQUEST_IN_PROGRESS` and `Retry-After: 5`.
- A completed request returns the stored HTTP 200 JSON response without re-execution.
- A different payload under the same key receives HTTP 409 `IDEMPOTENCY_KEY_REUSED`.
- Redis read/write failure prevents work and success delivery, returning HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE` with `Retry-After`.
- Only `ok`, `not_found`, `needs_clarification`, and deterministic `invalid_request` responses become COMPLETED. Internal 5xx, OpenAI/DB timeout, and `failed` responses are not completed-cache entries.

Error bodies use `{"status":"error","error":{"code":"...","message":"..."}}`. A missing header always returns HTTP 400 `IDEMPOTENCY_KEY_REQUIRED`; a requestId/stage mismatch returns HTTP 400 `INVALID_IDEMPOTENCY_KEY`.

`IN_PROGRESS` has a 60-second TTL, `COMPLETED` has a one-hour TTL, and there is no heartbeat. Completion and release require a matching execution token. The official [OpenAI Responses create contract](https://developers.openai.com/api/reference/cli/resources/responses/methods/create) does not expose a provider idempotency key, so Redis cannot guarantee exactly-once across the narrow crash window after the provider accepted a request but before the COMPLETED record was written.

[Checkpoint and retry behavior](../POLICY.md)

[Korean counterpart](../../../../ko/search-engine/application/code/IDEMPOTENCY_ko.md)
