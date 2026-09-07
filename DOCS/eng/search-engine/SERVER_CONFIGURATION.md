# Search Server Configuration

This document owns search-server environment settings, dependency connections, concurrency and input limits.
[Start and stop](SERVER_OPERATIONS.md), [monitoring configuration](../monitoring/CONFIGURATION.md).

[Korean counterpart](../../ko/search-engine/SERVER_CONFIGURATION_ko.md).

## 1. Configuration loading and startup validation

Configuration is loaded once when the application is created. `APP_ENV` accepts `local`, `test`, `development`, `staging`, and `production`; aliases `dev`, `stage`, and `prod` normalize to their canonical names, while any other value fails startup. Staging and production use production database-variable precedence and require a database URL when the repository backend is `auto`. Invalid backend names, API prefixes, IANA timezones, numeric ranges, and missing requirements for an active dependency likewise fail startup instead of failing on the first search request. The active `postgres` backend requires a database URL, and an active `openai` backend requires `OPENAI_API_KEY`. Progressive execution requires configured Redis connectivity and fails closed with HTTP 503 when it is unavailable. Credentials and connection URLs are excluded from the `Settings` representation so exception and debug output do not disclose them. Providers that are not active are not required to have credentials; `hybrid` metadata extraction without an OpenAI key continues to use its local fallback.

Process environment variables take precedence over `.env` and profile files even when their value is explicitly empty. An empty value can therefore disable an optional inherited setting; startup still fails when that setting is required by an active backend. Configuration caches must be reset through `clear_settings_cache()` in tests or runtime setup code that intentionally changes environment inputs.

## 2. Search idempotency Redis

Progressive `/input-pattern` and `/results` idempotency uses a dedicated Redis process, separate from Spring Session/SSE Redis. Local development uses `127.0.0.1:6380` when a developer starts a dedicated Redis. Central production deployment uses `redis:8.2-alpine` at the internal address `search-redis:6379`, requires a password, and enables AOF; see [CENTRAL_DEPLOYMENT.md](CENTRAL_DEPLOYMENT.md).
Each Python process creates one Redis client and connection pool during the FastAPI lifespan, reuses that pool for all idempotency Lua operations, and closes it during application shutdown. Do not create and close a new Redis client for each claim, completion, or release command.

```dotenv
SEARCH_IDEMPOTENCY_REDIS_HOST=127.0.0.1
SEARCH_IDEMPOTENCY_REDIS_PORT=6380
SEARCH_IDEMPOTENCY_REDIS_PASSWORD=
SEARCH_IDEMPOTENCY_REDIS_DATABASE=0
SEARCH_IDEMPOTENCY_REDIS_CONNECT_TIMEOUT=2s
SEARCH_IDEMPOTENCY_REDIS_COMMAND_TIMEOUT=2s
SEARCH_IDEMPOTENCY_REDIS_SSL_ENABLED=false
SEARCH_IDEMPOTENCY_REDIS_KEY_PREFIX=weasel:chart-search:idempotency
SEARCH_IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS=60
SEARCH_IDEMPOTENCY_COMPLETED_TTL_SECONDS=3600
SEARCH_IDEMPOTENCY_RETRY_AFTER_SECONDS=5
```

Every progressive request requires a stage-specific Idempotency-Key and uses Redis idempotency. Requests fail closed with HTTP 503 when Redis is unconfigured or a connection/write error occurs. The progressive V2 contract is always active.

## 3. Search concurrency and time budget

A **Uvicorn worker** is a web-server OS process. `SEARCH_MAX_CONCURRENCY` controls concurrent blocking search calls
within each process, using `SearchTaskRunner`, AnyIO `CapacityLimiter` and `to_thread.run_sync`.
These are separate settings. The repository's Docker command has no `--workers` override; Uvicorn's environment can
also select process count, so the command alone is not evidence of the live production topology.

The search concurrency default is 4. At that setting, ten independent search-stage calls reaching one process can
have up to four executing together while the remainder wait for a slot. The main server may also queue or reject
requests before they reach Python. Queue wait consumes the existing 60-second search-operation budget; exhaustion
is enforced at the existing deadline-aware I/O boundaries, not by forcibly killing every CPU calculation at 60 seconds.
The service does not automatically spawn more web processes when traffic increases. Concurrent calls can overlap
I/O; thread concurrency is not a guarantee of linear CPU-core speedup.

A search operation has a 60-second operational budget. `OPENAI_REQUEST_TIMEOUT_SECONDS` must be from 1 through 59 seconds, `SEARCH_IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS` must be at least 60 seconds, and the retry-after value must remain below the in-progress TTL. The synchronous search worker is not force-cancelled by an artificial asynchronous wrapper timeout; provider and repository operations must use bounded I/O timeouts so the worker can actually stop within the budget.
The request deadline starts before the worker waits for a concurrency slot, so queue time is included in the 60-second budget. Each OpenAI call and PostgreSQL operation derives its timeout from the remaining budget.

## 4. PostgreSQL pool and query limits

Each Python process owns one PostgreSQL connection pool for its FastAPI lifespan and shares it across repositories and readiness. The minimum pool size defaults to 1, the maximum defaults to `SEARCH_MAX_CONCURRENCY`, and acquisition defaults to 5 seconds, capped by the remaining request budget. PostgreSQL sessions are read-only and apply a statement timeout; one source-chart candle query loads at most the configured number plus one overflow-detection row.

```dotenv
DATABASE_CONNECT_TIMEOUT_SECONDS=5
DATABASE_STATEMENT_TIMEOUT_SECONDS=20
DATABASE_POOL_MIN_SIZE=1
DATABASE_POOL_MAX_SIZE=4
DATABASE_POOL_ACQUIRE_TIMEOUT=5s
DATABASE_MAX_SOURCE_CANDLES=3000
```

`DATABASE_MAX_SOURCE_CANDLES` limits only candles loaded for the source chart interval. It does not control historical candidate count. The valid historical-candidate target is `top_k * 10`, which means 100, 200, or 300 complete candidates for final result limits 10, 20, or 30. The repository may page through more feature rows when incomplete candle windows are excluded.

## 5. Image input limits

```dotenv
SEARCH_MAX_IMAGE_BYTES=8388608
SEARCH_MAX_IMAGE_PIXELS=12000000
SEARCH_MAX_IMAGE_DIMENSION=4096
```

The image limits mirror the shared frontend and Spring 8 MiB policy and remain enforced at this internal service boundary. `SEARCH_MAX_IMAGE_BYTES` may be lowered per environment but cannot exceed 8 MiB. Multipart input is streamed through the standard parser with 1 MiB bounded overhead rather than copied as one raw body. PNG/JPEG magic, explicit MIME agreement, pixel count, and side length are validated before OpenCV/OCR work begins.

## 6. OpenAI client and failure handling

When an OpenAI provider is active, the application creates one SDK client during its lifespan, shares its HTTP connection pool across metadata and intent calls, and closes it on shutdown. Expected provider timeouts, API failures, and invalid structured responses are converted to typed failures and use the documented local fallback. Unexpected programming errors are not swallowed. Safe failure logs include `request_id`, stage, elapsed time, and error type, but never credentials, raw prompts, or image data.

## 7. Configuration reference

Configuration precedence is process environment, then `.env.{APP_ENV}`, then `.env`, then code defaults. An explicitly empty process variable overrides file values and disables an optional setting.

| Area | Variables and current choices |
| --- | --- |
| Service | `APP_ENV`, `APP_NAME`, `API_PREFIX` |
| Repository | `SEARCH_REPOSITORY_BACKEND=auto\|memory\|postgres` |
| Database URL | local/test: `SEARCH_DATABASE_URL`, `DATABASE_URL`, `DB_LOCAL_URL`, `TEST_DB_URL`; staging/production: `SEARCH_DATABASE_URL`, `DATABASE_URL`, `DB_PROD_URL` |
| Database credentials | `SEARCH_DATABASE_USERNAME`, `SEARCH_DATABASE_PASSWORD`, `DATABASE_USERNAME`, `DATABASE_PASSWORD`, `DB_LOCAL_USERNAME`, `DB_LOCAL_PASSWORD`, `DB_PROD_USERNAME`, `DB_PROD_PASSWORD`; test-only `TEST_DB_USERNAME`, `TEST_DB_PASSWORD` |
| Query preparation | `DB_MIN_COVERAGE_RATIO`, `DB_START_TOLERANCE_INTERVALS` |
| Image/provider selection | `METADATA_EXTRACTOR_BACKEND=heuristic\|local_ocr\|hybrid\|openai`, `SEARCH_INTENT_RESOLVER_BACKEND=heuristic\|openai` |
| OpenAI | `OPENAI_API_KEY`, `OPENAI_METADATA_MODEL`, `OPENAI_INTENT_MODEL`, `OPENAI_REQUEST_TIMEOUT_SECONDS`, `OPENAI_METADATA_TIMEZONE` |
| Concurrency and image limits | `SEARCH_MAX_CONCURRENCY`, `SEARCH_MAX_IMAGE_BYTES`, `SEARCH_MAX_IMAGE_PIXELS`, `SEARCH_MAX_IMAGE_DIMENSION` |
| Progressive idempotency | Dedicated Redis variables in section 2 |

JDBC-style URLs are accepted and normalized by removing the `jdbc:` prefix. `auto` uses PostgreSQL when a database URL resolves and otherwise uses memory only in non-deployment environments. Staging and production reject `auto` without a database URL at startup.


## Account policy

Backend selection defines available implementations, not account eligibility. FREE requests always stay local even with OpenAI backends configured. PAID requests may use the configured providers; local-only configuration remains valid. Keep current local-only settings unless external calls are explicitly enabled operationally. Progressive Redis additionally retains an accepted-tier binding for completed TTL plus in-progress TTL; missing bindings require a new input stage.
