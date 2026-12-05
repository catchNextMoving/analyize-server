# Search Server Configuration

This document owns search-server environment settings, dependency connections, concurrency and input limits.
[Start and stop](SERVER_OPERATIONS.md), [monitoring configuration](../monitoring/CONFIGURATION.md).

[Korean counterpart](../../../ko/search-engine/operations/CONFIGURATION_ko.md).

## 1. Configuration loading and startup validation

Configuration is loaded once when the application is created. `APP_ENV` accepts `local`, `test`, `development`, `staging`, and `production`; aliases `dev`, `stage`, and `prod` normalize to their canonical names, while any other value fails startup. Staging and production use production database-variable precedence and require a database URL when the repository backend is `auto`. Invalid backend names, API prefixes, IANA timezones, numeric ranges, and missing requirements for an active dependency likewise fail startup instead of failing on the first search request. The active `postgres` backend requires a database URL, and an active `openai` backend requires `OPENAI_API_KEY`. Progressive execution requires configured Redis connectivity and fails closed with HTTP 503 when it is unavailable. Credentials and connection URLs are excluded from the `Settings` representation so exception and debug output do not disclose them. Providers that are not active are not required to have credentials; `hybrid` metadata extraction without an OpenAI key continues to use its local fallback.

Process environment variables take precedence over `.env` and profile files even when their value is explicitly empty. An empty value can therefore disable an optional inherited setting; startup still fails when that setting is required by an active backend.

## 2. Search idempotency Redis

Progressive `/input-pattern` and `/results` idempotency uses a dedicated Redis process, separate from Spring Session/SSE Redis. Local development uses `127.0.0.1:6380` when a developer starts a dedicated Redis. Central production deployment uses `redis:8.2-alpine` at the internal address `search-redis:6379`, requires a password, and enables AOF; see [CENTRAL_DEPLOYMENT.md](CENTRAL_DEPLOYMENT.md).
Client lifecycle details: [runtime code](../code/RUNTIME.md).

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
within each process. [Worker implementation](../code/RUNTIME.md).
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

## 4. Native CPU parallelism and OCR diagnostics

Each process owns a configurable pool of independent RapidOCR engines. Pool size 1 preserves the prior single-engine behavior; a larger pool allows that many OCR calls to execute concurrently without sharing mutable RapidOCR detector/classifier/recognizer state. Configure it from 1 through `SEARCH_MAX_CONCURRENCY`; changing it requires a process restart or redeployment.

OpenCV and RapidOCR's ONNX Runtime sessions keep their library defaults unless an explicit experiment setting is supplied. For isolated comparisons, the following settings are available:

```dotenv
OCR_ENGINE_POOL_SIZE=1
OPENCV_NUM_THREADS=
OCR_ONNX_INTRA_OP_THREADS=
OCR_ONNX_INTER_OP_THREADS=
```

Pool slots create their own detection, classification, and recognition sessions lazily on first use. `OPENCV_NUM_THREADS` is applied process-wide through OpenCV and verified by reading the value back. The two OCR settings are passed to every pool slot's RapidOCR ONNX Runtime sessions. Explicit thread values must be between 1 and the logical CPU count visible to the process. Empty values do not call `cv2.setNumThreads` and do not override RapidOCR's packaged ONNX Runtime values. These controls do not change ONNX Runtime's execution mode; in particular, configuring inter-op threads does not imply that the existing sequential graph execution became parallel. Increasing the pool multiplies model-session memory and potential native-thread demand, approximately `OCR_ENGINE_POOL_SIZE * OCR_ONNX_INTRA_OP_THREADS` for the configured intra-op upper bound before OpenCV and other work are considered.

When monitoring is active, `search_stage_duration_seconds` distinguishes `ocr_engine_pool_wait`, `ocr_engine_initialization` (one successful sample per lazily initialized slot), `ocr_inference_lock_wait`, and `ocr_inference`. `search_ocr_engine_pool_size` exposes the configured slots and `search_ocr_engines_active` exposes checked-out slots. Each slot retains its own defensive inference lock, while the pool checkout provides concurrency across independent engines. `search_runtime_threads{runtime,component,setting}` and the sanitized `runtime thread setting observed` event report values read back from the running OpenCV runtime and actual RapidOCR det/cls/rec ONNX sessions. ONNX Runtime reports `0` when its own default thread selection remains active; this is an observed runtime value, not a measured number of threads used by one inference.

For a controlled pool comparison, retain the same images, independent users, request duration, web-worker topology, `SEARCH_MAX_CONCURRENCY`, database state, container CPU allocation, and native-thread settings. Warm every slot before measurement, compare pool 1 with one larger value per run, and capture success count, completed-within-window throughput and drain count, latency distribution, host/container CPU and memory, all four OCR stage distributions, worker queue time, pool utilization, and observed runtime settings. Then tune native-thread settings separately. CPU reduction alone does not establish a latency or capacity improvement; compare correctness and response contracts as well.

## 5. PostgreSQL pool and query limits

Each Python process owns one PostgreSQL connection pool for its FastAPI lifespan and shares it across repositories and readiness. The minimum pool size defaults to 1, the maximum defaults to `SEARCH_MAX_CONCURRENCY`, and acquisition defaults to 5 seconds, capped by the remaining request budget. PostgreSQL sessions are read-only and apply a statement timeout; one source-chart candle query loads at most the configured number plus one overflow-detection row.

Every pool checkout runs psycopg-pool's `ConnectionPool.check_connection` before the connection reaches a caller. A dead idle connection is discarded and replaced by the pool, at the cost of one lightweight validation round trip per checkout. Because a connection can still fail after that check, each explicitly declared repository read operation may discard the failed connection and retry the whole read once on a new connection. Retryable failures are SQLSTATE class `08`, `57P01` (`AdminShutdown`), `57P02` (`CrashShutdown`), `57P03` (`CannotConnectNow`), and psycopg `OperationalError` or `InterfaceError` without a SQLSTATE. Statement timeout (`57014`), invalid SQL/schema errors, result-contract errors, pool acquisition timeout and all write operations are not retried. The retry has no separate time allowance: pool acquisition, connect and statement timeouts remain capped by the same remaining search deadline. This safety policy is fixed and adds no environment variable.

```dotenv
DATABASE_CONNECT_TIMEOUT_SECONDS=5
DATABASE_STATEMENT_TIMEOUT_SECONDS=20
DATABASE_POOL_MIN_SIZE=1
DATABASE_POOL_MAX_SIZE=4
DATABASE_POOL_ACQUIRE_TIMEOUT=5s
DATABASE_MAX_SOURCE_CANDLES=3000
```

`DATABASE_MAX_SOURCE_CANDLES` limits only candles loaded for the source chart interval. It does not control historical candidate count. The valid historical-candidate target is `top_k * 10`, which means 100, 200, or 300 complete candidates for final result limits 10, 20, or 30. The repository may page through more feature rows when incomplete candle windows are excluded.

## 6. Image input limits

```dotenv
SEARCH_MAX_IMAGE_BYTES=8388608
SEARCH_MAX_IMAGE_PIXELS=12000000
SEARCH_MAX_IMAGE_DIMENSION=4096
```

The image limits mirror the shared frontend and Spring 8 MiB policy and remain enforced at this internal service boundary. `SEARCH_MAX_IMAGE_BYTES` may be lowered per environment but cannot exceed 8 MiB. Multipart input is streamed through the standard parser with 1 MiB bounded overhead rather than copied as one raw body. PNG/JPEG magic, explicit MIME agreement, pixel count, and side length are validated before OpenCV/OCR work begins.

## 7. OpenAI client and failure handling

Client lifecycle details: [runtime code](../code/RUNTIME.md).

## 8. Configuration reference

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
| Concurrency and native runtime | `SEARCH_MAX_CONCURRENCY`, `OCR_ENGINE_POOL_SIZE`, optional `OPENCV_NUM_THREADS`, `OCR_ONNX_INTRA_OP_THREADS`, `OCR_ONNX_INTER_OP_THREADS` |
| Image limits | `SEARCH_MAX_IMAGE_BYTES`, `SEARCH_MAX_IMAGE_PIXELS`, `SEARCH_MAX_IMAGE_DIMENSION` |
| Progressive idempotency | Dedicated Redis variables in section 2 |

JDBC-style URLs are accepted and normalized by removing the `jdbc:` prefix. `auto` uses PostgreSQL when a database URL resolves and otherwise uses memory only in non-deployment environments. Staging and production reject `auto` without a database URL at startup.


## Account policy

Backend selection defines available implementations, not account eligibility. FREE requests always stay local even with OpenAI backends configured. PAID requests may use the configured providers; local-only configuration remains valid. Keep current local-only settings unless external calls are explicitly enabled operationally. Progressive Redis additionally retains an accepted-tier binding for completed TTL plus in-progress TTL; missing bindings require a new input stage.

## V2 retrieval settings

`SEARCH_RETRIEVAL_MODE=ann|exact` defaults to `ann`. ANN uses transaction-local `SEARCH_HNSW_EF_SEARCH=200` (40–1000), strict iterative scan and `SEARCH_HNSW_MAX_SCAN_TUPLES=20000` (1000–1000000); pgvector 0.8 or newer is required. `exact` disables vector-index ordering with an added zero-distance expression and is intended for controlled comparisons. Engine selection remains request-scoped through the registry; these settings never select V2 for a V1 request. Current supported window sizes remain 12–144.

Build an optional local index of every continuous closed Binance window for a selected interval and length with `python scripts/build_window_index.py --interval 1h --size 24`. Use `--all` for every supported interval and length, or `--interval 4h --all` for all lengths of one interval. The builder reads each interval once and publishes each length from that snapshot. `--missing-only` resumes coverage by skipping complete current-format files. Omit it to refresh existing candles. With an explicit `--through`, only files matching that cutoff are skipped. Configure `SEARCH_WINDOW_INDEX_ROOT` (default `artifacts/window-index` relative to the working directory) consistently for the builder and API. Build on storage visible to readers, with space for both generations and the SQLite WAL. A complete refresh reads a repeatable PostgreSQL snapshot, including historical corrections and deletions. The optional `--through` UTC-offset timestamp limits the latest close. Readers use a read-only connection and see a complete generation during replacement. SQLite must be able to read the database and its WAL side files when a writer is active. A rebuild writes format 3, including bounds for reading only competitive pages. Readers can memory-map up to 2 GiB per open SQLite file, subject to the SQLite build and operating system. Existing formats remain queryable before refresh. Refresh after changing the candle history or to adopt the newer layout. Missing or incompatible files leave ordinary PostgreSQL retrieval available.

A refresh checks all source batches, including the overlapping candles needed at each batch boundary. It reuses a chunk when the SHA-256 digest of its input timestamps, OHLC and quote volumes matches. The writer also remembers batches with enough bars but no contiguous window. It re-encodes changed chunks and removes chunks for deleted data or listings in the same SQLite transaction. Files built without source digests are populated on their first refresh. Use `--rebuild` to force encoding of every chunk. Run a refresh after ingestion or a historical correction to publish the updated history.

For broad, mixed-weight Binance searches, `python scripts/build_bar_index.py` publishes `native-bars.sqlite3` in `SEARCH_WINDOW_INDEX_ROOT`. This file holds raw closed spot and USD-M futures bars for supported intervals. Run the same command after ingestion or historical backfill. Each refresh reads all source bars in one repeatable PostgreSQL snapshot and writes only changed chunks plus catalog metadata in a single SQLite transaction. `--root` overrides the location and `--through` accepts an offset-aware close timestamp. Readers need the directory and any active WAL side files.

[Korean counterpart](../../../ko/search-engine/operations/CONFIGURATION_ko.md)
