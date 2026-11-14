# Runtime Code and Shared Resources

[Operator settings](../operations/CONFIGURATION.md) owns environment values and limits; this document owns object lifecycle and execution wiring.

## Search execution

`SearchTaskRunner` runs blocking searches through AnyIO `CapacityLimiter` and `to_thread.run_sync`. The request deadline starts before slot acquisition; deadline-aware provider and repository calls receive the remaining budget. This does not forcibly terminate CPU work at the deadline.

## Shared clients

Each FastAPI process creates one Redis client/pool for idempotency Lua operations and closes it during shutdown. Claim, completion and release reuse that client.

Each process also shares a PostgreSQL pool across repositories and readiness checks. The application lifespan owns opening and closing it. Pool checkout validates connection liveness before handing a connection to code. Search repositories declare their complete read operation through `PostgresConnectionFactory.run_read`; only that boundary can repeat once on a newly acquired connection after a retryable connection failure. The generic `connect()` context manager does not replay an arbitrary caller block. This closes the check-to-query race without applying automatic retry to writes or permanent database errors.

Both V1 and V2 candidate repositories use that read boundary. A V2 retry reapplies transaction-local HNSW settings and repeats all retrieval lanes and the candle-halo load on the new connection; partial results from the failed attempt are discarded. Statement timeouts and missing/incompatible sidecars are not retried. The retry shares the original request deadline.

When an OpenAI provider is active, one SDK client and HTTP pool are shared across metadata and intent calls, then closed on shutdown. Expected timeout/API/structured-response failures become typed failures with the documented local fallback. Programming errors are not swallowed. Diagnostic logs include request ID, stage, time and error type, never credentials, raw prompts or image data.

## Configuration in tests

`Settings` owns default values and semantic validation, grouped into service, database, image, idempotency and execution checks. Environment helpers only parse values and obtain their defaults from `Settings`. Environment loading retains dynamic pool sizing from search concurrency and intent-model inheritance from the metadata model.

Configuration is cached. Tests or setup code that deliberately changes environment inputs must call `clear_settings_cache()` before constructing an application with the new settings.

[Korean counterpart](../../../ko/search-engine/code/RUNTIME_ko.md)
