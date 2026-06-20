# Analyze Server Handoff

## Current Commit

```text
5737211 feat: 검색엔진 이미지 메타데이터와 tail 보강 구현
```

Working tree was clean immediately after this commit.

## What Was Completed

Implemented the MVP `FIXED_WINDOW` search-engine pipeline pieces needed before feature vectors are fully populated.

Completed areas:

- OpenAI image metadata extraction backend
- metadata smoke test script
- timezone-aware visible date range parsing
- inferred date range support from visible chart ticks
- DB OHLCV coverage policy
- recent DB tail missing detection
- image-based recent tail patching
- OpenCV image shape extraction MVP
- source-aware reranking behavior
- pipeline/core docs updates
- tests for DB partial coverage, recent tail patch success, and recent tail patch failure

Validation:

```text
.venv\Scripts\python.exe -m pytest
26 passed
```

OpenCV local check:

```text
opencv-python-headless: 4.13.0
numpy: 2.4.6
```

`testImg/testImg1.jpg` image extraction check:

```text
points: 48
quality: 1.0
warnings: []
```

## Key Environment Variables

```text
METADATA_EXTRACTOR_BACKEND=openai
OPENAI_API_KEY=...
OPENAI_METADATA_MODEL=...
OPENAI_REQUEST_TIMEOUT_SECONDS=20
OPENAI_METADATA_TIMEZONE=Asia/Seoul

SEARCH_REPOSITORY_BACKEND=auto
DATABASE_URL=...

DB_MIN_COVERAGE_RATIO=0.8
DB_ALLOWED_RECENT_MISSING_INTERVALS=2
DB_START_TOLERANCE_INTERVALS=2
```

`METADATA_EXTRACTOR_BACKEND` controls chart metadata extraction:

- `heuristic`: local text/filename hints only
- `openai`: send image bytes to OpenAI and parse structured chart metadata

OpenAI metadata model discussion:

- User prefers a cheaper/smaller vision-capable model if adequate.
- Current code uses whatever `OPENAI_METADATA_MODEL` is set to.
- Do not hard-code a model in code.

## Implemented Query Source Rules

The query source policy is now:

```text
1. Required metadata missing
   -> needs_clarification

2. DB has sufficient full coverage
   -> query_source = db_ohlcv

3. DB has sufficient coverage but only latest 1-2 intervals are missing
   -> warning = db_ohlcv_recent_lag
   -> patch the missing tail from image-extracted structure
   -> query_source = db_ohlcv_with_image_tail
   -> warning = image_tail_patched

4. Recent tail patch fails
   -> query_source = db_ohlcv_with_image_tail
   -> status = not_found
   -> warning = image_tail_patch_failed
   -> do NOT reroute to full image_extracted fallback

5. DB coverage is low or a large historical/middle/tail range is missing
   -> warning = db_ohlcv_partial_coverage
   -> try full image_extracted fallback

6. DB has no candles
   -> warning = db_ohlcv_not_found
   -> try full image_extracted fallback
```

Important user decision:

Do not use immediate exchange API calls on the request path to fill recent missing OHLCV. The user rejected that approach because high request volume would cause rate-limit/cost problems. Use image-based tail patching for the search request path. Exchange API backfill belongs in a separate collection/batch path.

## OpenCV Image Extraction Status

Current implementation is MVP-grade, not final production-grade.

Implemented in:

```text
app/features/chart_image.py
```

Current behavior:

- crops a mobile dark chart-like region
- detects green/red candle pixels
- splits the chart into target window bins
- produces `CandleFeaturePoint`
- interpolates empty bins from nearby points
- keeps contour-based candle separation as secondary fallback

Output feature point:

```text
price_level
signed_body_ratio
upper_wick_ratio
lower_wick_ratio
volume_ratio
```

`price_level` is currently close-position based:

```text
bullish candle -> body top as close
bearish candle -> body bottom as close
```

It is normalized image structure, not real OHLC price.

The user asked whether `price_level` could be changed to directional extreme:

```text
bullish -> high
bearish -> low
```

Answer: yes, easy to implement, but DB feature generation must use the same policy if comparing against DB vectors. Best future approach is a configurable policy:

```text
PRICE_LEVEL_MODE=close | directional_extreme
```

Do not change this until explicitly asked or until DB feature generation policy is updated together.

## OpenAI Metadata Smoke Test

Script:

```text
scripts/openai_metadata_smoke.py
```

Usage:

```powershell
.venv\Scripts\python.exe scripts\openai_metadata_smoke.py testImg\testImg1.jpg
```

This sends the image to OpenAI when `METADATA_EXTRACTOR_BACKEND=openai` and `OPENAI_API_KEY` are set.

The user already approved sending `testImg/testImg1.jpg` to OpenAI in the prior session. If running again in a new session, confirm approval if needed by tool policy.

Latest observed metadata result for `testImg1`:

```text
symbol: GUAUSDT
exchange: Binance
interval: 1d
date_range: approximately 2026-04-12 09:00 to 2026-06-20 09:00 Asia/Seoul
date_range_is_inferred: true
visible_time_ticks included 2026-04-12 09:00, 2026-05-10 09:00, 2026-06-07 09:00
```

## DB State Observed Locally

Using the current DB, `GUAUSDT 1d` data existed only through April:

```text
min open_time: 2025-12-21T09:00:00+09:00
max open_time: 2026-04-30T09:00:00+09:00
count: 131
market_type: USD_M_FUTURES
```

For the image-inferred range through June, DB coverage is not a recent 1-2 interval lag. It is a large missing tail, so it should fall back to `image_extracted`.

## Next Recommended Work

Start with end-to-end testing of the actual endpoint.

### 1. Run `/api/v1/searches` with `testImg/testImg1.jpg`

Goal:

```text
multipart image request
-> OpenAI metadata extraction
-> DB OHLCV lookup
-> DB coverage decision
-> image_extracted fallback or db_ohlcv_with_image_tail
-> candidate search response
```

Expected current behavior with the local DB:

```text
OpenAI extracts GUAUSDT / 1d / inferred date range
DB returns only April data
coverage is too low for recent lag
server uses image_extracted fallback
candidate search likely returns not_found if feature tables are still missing
```

Feature vectors are not required to test the pipeline up to candidate search. If feature tables are missing, the correct structured response is:

```text
status = not_found
warning = feature_table_not_found
```

### 2. Confirm response contract for Spring/main server

Document or verify how Spring should handle:

```text
needs_clarification
not_found + feature_table_not_found
not_found + image_tail_patch_failed
image_extracted fallback warnings
db_ohlcv_with_image_tail source
```

### 3. When feature tables are populated, test pgvector retrieval

Verify actual search against:

```text
chart_window_feature_fixed_12
chart_window_feature_fixed_24
chart_window_feature_fixed_48
chart_window_feature_fixed_96
```

Check:

```text
dimension matches
interval filters
metadata filters
topK behavior
distance ordering
```

### 4. Improve OpenCV extraction quality

Current extraction works for `testImg1`, but production needs:

```text
automatic chart region detection
indicator/overlay removal
theme-specific color thresholds
light theme support
monochrome candle support
volume area extraction if needed
more real fixture images
visual debug output for extraction
```

### 5. Add an API contract document

Recommended new doc:

```text
DOCS/ko/search-engine/API_CONTRACT_ko.md
DOCS/eng/search-engine/API_CONTRACT.md
```

Include:

```text
POST /api/v1/searches multipart request
POST /api/v1/analysis/search JSON request
SearchOption fields
query_source values
warning code handling
example responses
feature-table-missing behavior
```

## Useful Commands

Run tests:

```powershell
.venv\Scripts\python.exe -m pytest
```

OpenAI metadata smoke test:

```powershell
.venv\Scripts\python.exe scripts\openai_metadata_smoke.py testImg\testImg1.jpg
```

Local OpenCV extraction quick check:

```powershell
.venv\Scripts\python.exe -c "from pathlib import Path; from app.features.chart_image import ImageShapeExtractor, ExtractedChartMetadata; from app.domain.enums import CandleInterval; from app.schemas.analysis import DateRange; from datetime import datetime, timezone; data=Path('testImg/testImg1.jpg').read_bytes(); meta=ExtractedChartMetadata(symbol='GUAUSDT', interval=CandleInterval.ONE_DAY, date_range=DateRange(start_time=datetime(2026,4,12,9,tzinfo=timezone.utc), end_time=datetime(2026,6,20,9,tzinfo=timezone.utc)), warnings=[]); r=ImageShapeExtractor().extract_shape_points(meta, data, 48); print({'points': len(r.points), 'quality': r.quality.quality_score, 'warnings': [(w.code.value, w.message) for w in r.warnings]})"
```

## Interaction Notes

The user wants direct progress on search-engine server tasks only. Avoid listing main-server work unless it is explicitly framed as an integration contract.

The user strongly prefers concrete implementation steps over vague planning.

Commit message style from `agent.md` and prior user corrections:

```text
feat: 한글 설명
fix: 한글 설명
docs: 한글 설명
```

English conventional prefix is expected; the subject body should be Korean.
