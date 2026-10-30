# Backend Integration Contract

This document contains only the cross-project contract between Spring and the FastAPI Search Engine Server. Search-server internals are documented in [PIPELINE.md](../../PIPELINE.md); Spring implementation choices that do not affect this contract remain Spring-owned.

## 1. Service Boundary

Spring owns authentication, authorization, user-facing persistence, billing or credit changes, chat state, attachment authorization, durable search orchestration, and final result persistence.

The Search Engine Server owns chart metadata and shape extraction, search-intent resolution, source OHLCV reads, fixed-window feature construction, historical candidate search, reranking, and structured search responses. It writes only analysis-owned caches, read models, feature indexes, and idempotency state.

## 2. Endpoints

| Endpoint | Input | Purpose |
| --- | --- | --- |
| `POST /api/v1/searches/input-pattern` | multipart `request` JSON and optional `image` | Analyze the source chart and return a portable search checkpoint |
| `POST /api/v1/searches/results` | JSON | Search and rerank from the persisted checkpoint |
| `POST /api/v1/searches` | multipart `request` JSON and optional `image` | Backward-compatible integrated analysis and search |
| `POST /api/v1/analysis/search` | JSON | Internal image-free integrated search |

The multipart part names are exactly `request` and `image`. The image is optional, but when present it must be JPEG or PNG and stay within the configured byte, pixel, and dimension limits. See [API_CONTRACT.md](API_CONTRACT.md) for the complete payload and error schemas.

## 3. Progressive Checkpoint Contract

A successful `/input-pattern` response returns the progressive V2 checkpoint fields:

```text
input_pattern
search_context
effective_search_options
effective_search_options_hash
```

Spring persists and passes these values back exactly as returned. It does not reconstruct the feature vector, recompute effective options, or recompute the canonical options hash. `search_context` is self-contained JSON and does not depend on a Python process or temporary file.

`/results` validates the effective-options hash, `featureVersion`, and `contextSchemaVersion` before candidate work. Spring must treat HTTP `409` version/hash mismatches as a failed search contract rather than retrying with modified data.

## 4. Idempotency Contract

Progressive technical retries use stage-specific headers:

```text
Idempotency-Key: chart-search:{requestId}:input-pattern
Idempotency-Key: chart-search:{requestId}:results
```

A valid stage-specific header is required. Redis ownership is acquired before OpenAI calls or major search work. Concurrent duplicates return `REQUEST_IN_PROGRESS`, key reuse with a different payload returns `IDEMPOTENCY_KEY_REUSED`, and an unavailable idempotency store returns `IDEMPOTENCY_STORE_UNAVAILABLE`. Completed responses are reused without executing the stage again.

The dedicated search-idempotency Redis must not be shared with Spring Session or SSE Redis.

## 5. Outcome Contract

Normal search outcomes are HTTP 200 domain responses with one of:

```text
ok
needs_clarification
invalid_request
not_found
failed
```

Progressive infrastructure and contract failures use HTTP `400`, `409`, or `503` with a machine-readable error code. Spring should preserve the code and use `request_id`, `thread_id`, and `user_message_id` as available trace keys.

A successful progressive search may still contain `result_set.status=not_found`. Expected market-data, candidate-repository, and ranking-data failures are returned as structured warnings such as `market_data_lookup_failed`, `candidate_search_failed`, and `ranking_failed`; raw provider or database exceptions are not part of the contract.

## 6. Completion Conditions for Cross-Project Integration

Integration is complete when:

- Spring sends the documented multipart or JSON shape and stable `request_id`.
- Progressive retries use the exact stage-specific idempotency key.
- Spring persists and returns the V2 checkpoint and effective options unchanged.
- Spring distinguishes HTTP contract/infrastructure errors from HTTP 200 domain outcomes.
- User-facing persistence and state changes remain in Spring.

Detailed contracts:

- [API_CONTRACT.md](API_CONTRACT.md)
- [PROGRESSIVE_ENDPOINTS_FOR_SPRING.md](PROGRESSIVE_ENDPOINTS.md)
- [Search-server configuration](../../operations/CONFIGURATION.md)
- [Monitoring integration](../../monitoring/integration/MAIN_SERVER_INTEGRATION.md)


## Image replacement outcome

`needs_clarification` with `image_replacement_required` and `missing_fields=["image"]` means the image could not be recognized. Localize the reattachment notice from those codes; do not parse or forward `warnings[].message` as required user copy. Do not persist a successful checkpoint or call `/results`. Spring owns any request/message status persistence. The search server stores the rejection response in its dedicated idempotency Redis, not as a successful search result.

An identical technical retry reuses that response. A replacement image is a new logical request: use a new `request_id` and its corresponding stage key. Reusing the old key with changed image bytes returns `IDEMPOTENCY_KEY_REUSED`. Redis execution version `account-policy-v1` isolates responses produced before the current image-admission and local-intent warning policy; existing keys expire normally. Deployments should drain in-flight requests when switching execution versions, since different versions do not share execution ownership.

## Account tier and condition notices

Send top-level `account_tier: "FREE" | "PAID"` in both progressive stages and integrated requests. Omission means FREE; explicit null and any other value are rejected. Spring owns eligibility and must persist the tier accepted at reception for all stages/retries.

FREE never calls external AI. Complex text returns `account_tier_restricted` while ordinary chart-shape search continues; those conditions were not applied. PAID permits configured advanced processing without requiring an external call. Preserve warnings with final results and subsequent reads; `/results` does not regenerate input warnings.

Result DTOs, `search_context`, and effective-options hashing stay unchanged. Search Redis holds the accepted request tier. HTTP 409 `ACCOUNT_TIER_MISMATCH` rejects changed tiers; `ACCOUNT_TIER_CONTEXT_MISSING` means the tier record expired/is absent and requires a new input-pattern logical request. Redis faults fail closed with HTTP 503. Roll out search-server reception first, drain in-flight requests at transition, and recreate old checkpoints through the input stage.

[Korean counterpart](../../../../ko/search-engine/application/integration/SPRING_INTEGRATION_ko.md)

## Candidate error-contract handoff

The current search response keeps `candidate_search_failed` and its existing warning shape. A follow-up contract proposes optional `warnings[].reason`; this field is not emitted yet (see the API contract). The Spring warning DTO currently declares only code/message with strict unknown-field handling, so DTO acceptance must precede emitting a new field. Spring's current `SearchEngineFailureCodeMapper.fromResponse` takes only the warning code and maps this failure to `SEARCH_ENGINE_UNAVAILABLE`, losing the timeout distinction. Spring must carry/persist the reason through its response DTO and result/checkpoint/error storage and retrieval, use `repository_timeout` for timeout presentation (existing `SEARCH_ENGINE_TIMEOUT` is available), and reserve unavailable presentation for actual repository unavailability. Keep a generic fallback when the reason is absent, including cached legacy responses. Treat `repository_invalid_response` as data/index failures rather than connectivity proof. Do not parse diagnostic messages. Spring/frontend changes are a separate rollout dependency; deploying this server alone does not change the public error code or screen copy. Cover integrated/progressive failures, persistence/retrieval, and reason-absent responses in that project.
