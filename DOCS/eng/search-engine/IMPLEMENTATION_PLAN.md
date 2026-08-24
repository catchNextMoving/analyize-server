# Search Engine Server Implementation Plan

This document records the current implementation state and remaining work for the FastAPI Search Engine Server. Settled behavior belongs in `CORE.md`, `PIPELINE.md`, and `API_CONTRACT.md`; this document lists only active scope and actionable follow-up work.

The implemented search profile is `FIXED_WINDOW`. `MULTI_SCALE` remains deferred and is not part of the active API contract.

The Korean pair document is `DOCS/ko/search-engine/IMPLEMENTATION_PLAN_ko.md`.

## 1. Current Implementation

### HTTP and contracts

- Integrated endpoints:
  - `POST /api/v1/searches` multipart search
  - `POST /api/v1/analysis/search` internal JSON search
- Progressive endpoints:
  - `POST /api/v1/searches/input-pattern`
  - `POST /api/v1/searches/results`
- Typed liveness and readiness endpoints
- Strict Pydantic request/response models with unknown-field rejection, finite-number checks, timezone-aware timestamps, and nested domain validation
- Domain states `ok`, `needs_clarification`, `invalid_request`, `not_found`, and `failed`
- Progressive HTTP `400`/`409`/`503` infrastructure and contract errors
- V2 `search_context`, effective options, canonical option hash, feature version, and context-schema version validation

### Query preparation and image analysis

- Request, filename, prompt, local OCR, optional OpenAI vision, and market-catalog metadata resolution
- Local OpenCV/RapidOCR extraction for symbol, interval, date ticks, visible date range, candle count, chart region, candle bodies, and wicks
- Explicit image quality and reattachment outcomes instead of silent fallback to fabricated metadata
- PostgreSQL source OHLCV coverage selection
- Recent DB-tail patching from image structure when coverage is otherwise usable
- Image-extracted fixed-window fallback for charts that are absent from the crypto source database
- Supported intervals: `5m`, `15m`, `30m`, `1h`, `4h`, `1d`, `3d`, `1w`
- Supported window sizes: `12`, `24`, `48`, `72`, `96`, `120`, `144`
- Feature version `chart-window-v1` with four values per candle

### Search and ranking

- pgvector L2 candidate search with feature-table routing by window size
- Scope and metadata filters for interval, symbol, asset class, instrument type, product form, time range, and quote-volume thresholds
- Short-interval corpus guard for Binance `BTCUSDT` and `ETHUSDT` `SPOT`/`USD_M_FUTURES`
- Candidate candle batch loading and completeness/continuity validation
- Ranked feature-row pagination until the valid candidate target (`top_k * 10`) is filled or exhausted
- Deterministic candidate and final ranking order
- Source-aware reranking for price shape, candle shape, wick structure, volume pattern, and volatility
- Shared `SearchExecutionService` behavior for integrated and progressive flows

### Runtime and external I/O

- Application-lifetime `AnalysisService`, PostgreSQL pool, Redis client, and optional OpenAI client
- Bounded concurrency with queue time included in the 60-second search budget
- Read-only PostgreSQL sessions, statement deadlines, pool-acquisition deadlines, and source-candle result limits
- Dedicated Redis execution ownership with token-checked completion and release
- Typed provider/repository failures, including invalid DB candle materialization, without exposing raw external exceptions
- Bounded streaming multipart parsing and JPEG/PNG byte, pixel, dimension, and MIME/signature validation
- CORS intentionally absent because Spring is the caller

## 2. Current Pipeline

```text
request + optional image
-> request/metadata/intent/catalog resolution
-> required-scope validation
-> DB OHLCV or image-based query preparation
-> fixed-window feature creation
-> effective search-option construction
-> pgvector candidate lookup
-> complete-candidate backfill and candle batch load
-> source-aware reranking
-> integrated or progressive response mapping
```

Both public flows share query policies and search execution. Progressive `/input-pattern` returns a process-independent checkpoint; `/results` validates that checkpoint and may reload current DB market data for `db_ohlcv` queries.

## 3. Active Rollout Configuration

Safe local defaults:

```dotenv
SEARCH_REPOSITORY_BACKEND=auto
METADATA_EXTRACTOR_BACKEND=local_ocr
SEARCH_INTENT_RESOLVER_BACKEND=heuristic
PROGRESSIVE_RESPONSE_V2_ENABLED=false
SEARCH_IDEMPOTENCY_REQUIRED=false
```

Production rollout order:

1. Configure PostgreSQL and dedicated search-idempotency Redis.
2. Enable and observe the progressive V2 response contract with Spring.
3. Enable required `Idempotency-Key` mode after every caller sends stage-specific keys.
4. Keep `hybrid` or `openai` metadata extraction disabled unless image transfer is allowed and credentials are configured.

## 4. Remaining Work

1. Complete production rollout and observation of progressive V2 and required-idempotency modes.
2. Generate and verify fixed-window feature tables against representative live market data.
3. Measure response size, latency, candidate exclusion/backfill frequency, and search quality with production-like datasets.
4. Expand local OCR/image-shape regression coverage for additional exchanges, light themes, low-resolution images, and cropped layouts.
5. Build ranking-quality regression datasets for price, candle, wick, volume, and volatility behavior.
6. Define explicit migration policy for future feature, context-schema, ranking, and market-data versions.
7. Introduce a durable job flow only if production image/provider/search latency can no longer fit the synchronous 60-second budget.

## 5. Deferred Scope

- `MULTI_SCALE` feature tables and API profile
- New distance metrics beyond the currently enabled L2 contract
- Direct mutation of Spring-owned user, billing, chat, attachment, or final-result state
- Paid provider calls from automated tests

## 6. Verification Coverage

The repository includes contract, API, image-input, OCR, feature, candidate, ranking, concurrency, PostgreSQL, Redis, provider-client, progressive-idempotency, and structured-failure tests. Real Redis multi-process verification remains opt-in through `SEARCH_IDEMPOTENCY_REDIS_TEST_HOST` and related variables. Production smoke and quality measurements remain operational work rather than automated-test substitutes.
