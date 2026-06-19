# Search Engine Server Implementation Plan

This document tracks the FastAPI search-engine server implementation order and current status based on the MVP search design in `CORE.md`.

The Korean pair document is `DOCS/ko/search-engine/IMPLEMENTATION_PLAN_ko.md`.

## Current Implementation Scope

The search-engine server now has both PostgreSQL/pgvector adapters and in-memory development adapters. When database environment variables are present, it uses PostgreSQL. When they are absent, as in local unit tests, it falls back to in-memory adapters.

Implemented:

- `POST /api/v1/analysis/search` internal search endpoint
- Pydantic request/response schemas
- Search statuses
  - `ok`
  - `needs_clarification`
  - `invalid_request`
  - `not_found`
  - `failed`
- MVP interval enum
  - `1h`
  - `4h`
  - `1d`
  - `3d`
  - `1w`
- MVP window size and stride constants
  - `12 -> 4`
  - `24 -> 8`
  - `48 -> 16`
  - `96 -> 32`
- candle window embedding v1
  - `price_level`
  - `signed_body_ratio`
  - `upper_wick_ratio`
  - `lower_wick_ratio`
- nearest `window_size` selection from query candle count
- fixture-based candidate search adapter
- PostgreSQL source OHLCV read adapter
- pgvector `embedding <-> query_vector` candidate search adapter
- second-stage reranking from candidate source candles
- endpoint and feature unit tests

## Current Pipeline

```text
Receive Spring internal request shape
-> validate required symbol/interval/date_range
-> return needs_clarification when required metadata is missing
-> fetch query candles from PostgreSQL market data adapter
-> build candle window embedding
-> run primary candidate search through PostgreSQL pgvector adapter
-> rerank candidates from source candles
-> return structured AnalysisSearchResponse
```

When database environment variables are absent or `SEARCH_REPOSITORY_BACKEND=memory` is set, the same flow runs with in-memory fixture adapters.

## Not Production-Ready Yet

The following pieces are intentionally left as adapters or placeholders:

- deployment-time database environment injection and smoke validation
- detailed metadata filter to SQL conversion
- image OCR/chart metadata recognition
- image-extracted fallback when DB source is unavailable
- LLM-based natural-language intent parsing
- production logging with per-stage elapsed time
- request timeouts and external dependency error mapping

## Main Server Dependencies

Work expected on the main server, batch server, or core module:

- create source candle tables and partitions
- create `chart_window_feature_12/24/48/96` parent tables
- create interval-specific feature partitions
- enable pgvector and create HNSW indexes
- batch-generate candle window embeddings
- persist feature metadata
- create a read-only FastAPI database account and inject environment variables
- own user auth, credits, chat persistence, and result persistence

## Next Implementation Order

1. Run a search endpoint smoke test against the real local/production DB environment.
2. Expand detailed metadata filters into SQL predicates.
3. Regression-test reranking score formulas with small fixture datasets.
4. Add an image metadata extraction interface.
5. Implement the image-extracted fallback policy and quality threshold.
6. Add per-stage logging and request tracing.
7. Align operational error codes and Spring-persistable response contracts with backend docs.

## Test Direction

Current tests validate the following without a database:

- `needs_clarification` response contract
- successful memory fixture-adapter response contract
- Spring database environment reuse
- candle embedding dimension and price normalization
- existing health endpoint

Additional tests to add when production adapters are connected:

- DB read failures and timeouts
- interval/window table routing
- metadata filter application
- pgvector candidate count and ordering
- reranking score regression
