# Checkpoint and Retry Policy

[Documentation map](../INDEX.md) · [End-to-end flow](../PIPELINE.md)

## Checkpoint lifecycle

`/input-pattern` produces `input_pattern`, self-contained JSON `search_context`, `effective_search_options` and its canonical hash. Spring persists and returns these values unchanged. `/results` validates option hash, feature version and context version before candidate work. Integrated responses retain their legacy unbound context.

For DB-origin queries, source candles are loaded after a successful non-empty candidate lookup. `/results` may read newer market data: an uncached retry can differ until a completed response is stored. Portable calculation context and Redis execution/tier coordination are separate responsibilities.

## Retry ownership

Both progressive stages require stage-specific idempotency keys. Acquire ownership before providers or major search work, reuse completed results, and reject changed payloads. Redis errors fail closed. Only the matching execution token can complete or release a claim. Technical retries and new logical requests are distinct: replacement images, changed prompts or tiers require new request IDs.

### Progressive tier binding

Before executing or replaying either progressive stage, the dedicated search Redis atomically binds/checks `request_id` and the accepted tier. Only `/input-pattern` can initialize the binding. It is shared across processes and stages; a prompt or options change cannot upgrade it. Request payload hashes include the normalized top-level tier, so omission and explicit FREE are equivalent.

A mismatch returns HTTP 409 `ACCOUNT_TIER_MISMATCH` before provider/search work or cached-response reuse. An absent/expired binding at `/results` returns HTTP 409 `ACCOUNT_TIER_CONTEXT_MISSING`; corrupt records or Redis failure return HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`. A missing binding is not reconstructed from the result request. Start a new input-pattern logical request when the context is missing. Editing a prompt or changing an accepted tier also requires a new request ID.

The binding TTL is completed-response TTL plus in-progress TTL and is refreshed on a matching check. No user/account/billing state is stored here. The calculation checkpoint stays self-contained; authorization consistency additionally requires this Redis record. Execution version `image-metadata-v1` isolates earlier response caches. Deploy search-server reception before Spring starts sending the field. Drain old in-flight searches at rollout; old checkpoints have no tier binding and require a fresh input-pattern request.


[Redis implementation and crash limits](code/IDEMPOTENCY.md)

[Korean counterpart](../../../ko/search-engine/application/POLICY_ko.md)
