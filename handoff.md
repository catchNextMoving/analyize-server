# Search Engine Server Handoff

## Current Baseline

- Active branch: `refactor/search-contract-hardening`
- Pull request: [#8](https://github.com/catchNextMoving/analyize-server/pull/8) against `develop`
- Service: FastAPI Search Engine Server
- Active profile: `FIXED_WINDOW`
- Feature/context versions: `chart-window-v1` / `chart-search-context-v1`

The branch contains the full search-server refactor. Do not restart from the former OpenAI-first MVP or the old monolithic `AnalysisService` structure.

## Current Architecture

```text
HTTP boundary
-> SearchRequestResolver
-> QueryPreparationService
-> SearchExecutionService
-> SearchResponseMapper
```

- Local OpenCV/RapidOCR metadata extraction is the safe default.
- OpenAI metadata and intent providers are optional, shared application-lifetime clients.
- PostgreSQL is read-only for source candles, feature tables, and candidate candles.
- Dedicated Redis owns progressive-stage idempotency.
- Integrated and progressive flows share search-option policy and candidate/ranking execution.
- Candidate search fills the valid candidate target after excluding incomplete candle windows.
- Invalid external candle rows become typed repository failures instead of raw HTTP 500 errors.

## Public Endpoints

```text
POST /api/v1/searches
POST /api/v1/searches/input-pattern
POST /api/v1/searches/results
POST /api/v1/analysis/search
GET  /api/v1/health
GET  /api/v1/health/readiness
```

See `DOCS/eng/search-engine/application/integration/API_CONTRACT.md` and `DOCS/eng/search-engine/application/integration/PROGRESSIVE_ENDPOINTS.md` before changing an external contract.

## Local Runtime

Recommended local dependencies:

```text
PostgreSQL: configured from .env profile variables
Search idempotency Redis: 127.0.0.1:6380
Search server: 127.0.0.1:8000
```

Safe defaults remain `local_ocr`, heuristic intent, and staged progressive/idempotency flags. The application validates active dependency configuration at startup and exposes configured dependency state through `/api/v1/health/readiness`.

## Remaining Work

- Observe and finish Spring progressive V2 and required-idempotency rollout.
- Generate and verify fixed feature tables with representative live market data.
- Measure production-like response size, latency, candidate backfill frequency, and result quality.
- Expand OCR/image and ranking regression datasets.
- Define future feature, context, ranking, and data-version migration policy.

## Documentation Map

- `DOCS/eng/search-engine/INDEX.md`: current feature policies and documentation map
- `DOCS/eng/search-engine/PIPELINE.md`: current internal flow
- `DOCS/eng/search-engine/application/integration/API_CONTRACT.md`: public request/response contract
- `DOCS/eng/search-engine/application/integration/SPRING_INTEGRATION.md`: Spring/Search cross-project contract
- `DOCS/eng/search-engine/operations/SERVER_OPERATIONS.md`: local and deployment operations
- `DOCS/eng/search-engine/ROADMAP.md`: current status and remaining work
- `DOCS/eng/refactoring/FULL_CODEBASE_REFACTORING.md`: completed refactor audit record

English and Korean document pairs must remain synchronized. `README.md` is changed only when explicitly requested.
