# Search Engine Server Implementation Plan

This document tracks the FastAPI search-engine server implementation order and current status based on the MVP search design in `CORE.md`.

The MVP implementation target is the `FIXED_WINDOW` profile. `MULTI_SCALE` remains a design topic only and is not part of the current MVP implementation work.

The Korean pair document is `DOCS/ko/search-engine/IMPLEMENTATION_PLAN_ko.md`.

## Current Implementation Scope

Implemented:

- `POST /api/v1/analysis/search` JSON search endpoint
- `POST /api/v1/searches` multipart image search endpoint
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
- MVP fixed window size and stride constants
  - `12 -> 4`
  - `24 -> 8`
  - `48 -> 16`
  - `96 -> 32`
- candle window embedding v1
  - `price_level`
  - `signed_body_ratio`
  - `upper_wick_ratio`
  - `lower_wick_ratio`
- structural feature point creation from real OHLC
- normalized structural feature point interface for image fallback
- first-pass optional OpenCV image shape extractor
  - green/red candle body color masks
  - `CandleFeaturePoint` creation from body/wick structure
  - fallback failure warning when quality is too low
- nearest `window_size` selection from query candle count
- PostgreSQL source OHLCV read adapter
- pgvector `embedding <-> query_vector` candidate search adapter
- metadata filter SQL/adapter support
  - excluded symbols
  - market types
  - time range
  - average/maximum/total quote volume
  - volume spike ratio
- in-memory development adapter
- second-stage reranking from candidate source candles
- source-aware reranking weights for `db_ohlcv` and `image_extracted`
- OpenAI chart metadata extraction adapter
- local OpenCV/OCR chart metadata extraction adapter
  - OCR with RapidOCR ONNX runtime
  - rule parser for symbol/interval/x-axis ticks
  - visible date-range estimation from x-axis tick positions
- natural-language/SearchOption interpretation resolver
  - default `HeuristicSearchIntentResolver`
  - OpenAI structured-output `OpenAISearchIntentResolver`
  - metadata supplements, hard filters, and rerank-weight merging
- metadata confidence/uncertain field policy
  - low-confidence required metadata is not used for search
  - required fields listed in `uncertain_fields` lead to `needs_clarification`
  - one-sided start/end time produces `partial_date_range`
- endpoint and feature unit tests

## Current Server Pipeline

Detailed decisions live in `PIPELINE.md`.

```text
Receive image/request
-> chart metadata extraction
   -> production setting: OpenAI Responses API structured output
   -> cost-reduction setting: local OpenCV/OCR extractor
   -> development default: request/filename heuristic extractor
-> natural language search intent resolution
   -> production setting: OpenAI Responses API structured output
   -> development default: heuristic resolver for explicit slots only
-> return needs_clarification when symbol/interval/date_range is missing
-> fetch query source OHLCV from PostgreSQL
-> when OHLCV exists, build embedding from db_ohlcv source
-> when OHLCV is missing, attempt image_extracted fallback
-> build fixed_window embedding
-> search pgvector candidates
-> rerank from candidate source OHLCV
-> assemble source-aware scores
-> return AnalysisSearchResponse
```

Server implementation can continue even before feature vectors exist in the database. When fixed feature tables are absent, the PostgreSQL candidate adapter returns a structured `not_found` response with a `feature_table_not_found` warning.

## Environment Settings

Main search-engine server settings:

```text
SEARCH_REPOSITORY_BACKEND=auto|memory|postgres
METADATA_EXTRACTOR_BACKEND=local_ocr
SEARCH_INTENT_RESOLVER_BACKEND=heuristic|openai
OPENAI_API_KEY=...
OPENAI_METADATA_MODEL=gpt-5.5
OPENAI_INTENT_MODEL=gpt-5.5
OPENAI_REQUEST_TIMEOUT_SECONDS=20
```

Metadata extraction is selected with `METADATA_EXTRACTOR_BACKEND=local_ocr|hybrid|openai`. The safe default is `local_ocr`. `hybrid` runs OpenCV/RapidOCR first and calls OpenAI vision only for missing source metadata; enable it only after product policy and user consent allow external image transfer. It falls back to local OCR when no API key is configured.

`SEARCH_INTENT_RESOLVER_BACKEND=heuristic` is the local/test default. `openai` uses OpenAI structured output to interpret `prompt_text` into metadata supplements, hard filters, and reranking weights.

## Short-Interval Support

The search-server supports the following short-interval policy:

- `5m`, `15m`, and `30m` parsing in request, OCR, heuristic intent, and OpenAI structured-output paths
- minute-level `SAME_TIME_UNIT` grouping
- the existing fixed-window sizes up to `144`
- candidate guards that limit short intervals to Binance `BTCUSDT` and `ETHUSDT` for `SPOT` and `USD_M_FUTURES`

## Local OCR Regression Coverage

The committed local-image regression set now covers:

- Binance mobile dark-theme charts with selected `1h`, `4h`, and `1d` intervals
- the same Binance daily chart at full, approximately 200 KB, and approximately 100 KB JPEG quality
- a Korean stock mobile chart with a locally detected daily tab and candle-count badge
- an unlabeled light-theme desktop chart, which must not invent symbol or interval metadata
- rejection of compact volume-axis labels such as `9.15M` and `11.3M` as time ticks

## Next Implementation Order

1. Expand the remaining quality validation for the local OCR metadata extractor
   - additional non-Binance exchange layouts
   - light-theme desktop screenshots that explicitly display symbol and interval metadata
   - additional low-resolution and aggressively cropped screenshots
   - confidence thresholds and OpenAI fallback criteria
2. Harden the OpenCV image shape extractor
   - chart region crop detection
   - theme-specific color threshold calibration
   - monochrome candle support
   - quality threshold tuning with real sample images
3. Smoke-test metadata/search intent extraction against the real API
   - validate OpenAI response schema compatibility
   - inspect confidence, uncertain-field, and unsupported-intent quality with real chart images and prompts
4. Add reranking regression datasets
   - price shape
   - body/wick structure
   - volume pattern
   - volatility
5. Add request-stage logging and elapsed-time metrics
6. Run production smoke tests
   - DB OHLCV lookup
   - fixed feature table routing
   - pgvector candidate search

## Test Direction

Current tests validate:

- `needs_clarification` response contract
- successful memory fixture-adapter response contract
- multipart image endpoint filename metadata fallback
- DB miss followed by image-extracted fallback
- fixed feature table absence response
- candle/feature point embedding dimension and price normalization
- source-aware reranking
- settings loading
- health endpoint

Additional tests to add:

- natural-language/SearchOption resolver unit tests
  - market/date/symbol hard filters
  - volume-related intent parsing
  - rerank weight adjustment
  - unsupported-condition handling
- OpenAI metadata adapter response parsing
- local OCR metadata parser and backend factory unit tests
- OpenCV extractor tests with real image fixtures
- metadata confidence response policy
- pgvector candidate search SQL filters
- reranking score regression
