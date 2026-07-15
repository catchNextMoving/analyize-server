# Search Engine Server Internal Pipeline

This document defines how the FastAPI search-engine server handles image input and search options for the MVP `FIXED_WINDOW` search.

`MULTI_SCALE` is not part of the MVP implementation scope, so this document does not define concrete work units for it.

## 1. Input

The search-engine server exposes two endpoints.

```text
POST /api/v1/analysis/search
- JSON request
- used for internal calls or tests when metadata is already structured

POST /api/v1/searches
- multipart request
- request: application/json part, AnalysisSearchRequest JSON
- image: optional image/jpeg or image/png file
```

For backward compatibility, the server also accepts `request` as a plain form text field containing a JSON string.

The HTTP input adapter first reads `request` and `image` through FastAPI/Starlette's multipart form parser. If `request` is not available as a normal form key, the adapter scans the raw multipart body by boundary and recovers either the `name=request` part or an `application/json` part. This fallback is a compatibility layer for differences between Spring `RestClient` `application/json` multipart parts and python-multipart parsing. The recovered JSON must still pass the existing `AnalysisSearchRequest` Pydantic validation.

If the `request` part is still missing, the server returns `400` with `missing_request_part` detail. The detail includes a summary of part names, filenames, and content types recognized by the form parser and raw parser for E2E debugging.

Search execution logic does not use natural language directly. Natural language first goes through search-intent interpretation and is normalized into `SearchOption`, metadata supplements, filters, and reranking weights. Search then runs from those structured settings.

## 2. Chart Metadata Extraction

Fields to extract from the image:

```text
symbol
exchange
interval
visible_start_time
visible_end_time
chart_type
confidence
uncertain_fields
```

The current search pipeline always uses `local_ocr` for metadata extraction. Runtime backend selection by environment variable is disabled for metadata extraction.

```text
local_ocr
  - trusts request fields and filename/prompt hints first
  - decodes images and writes debug crops with OpenCV
  - reads symbol, interval, and x-axis tick text with RapidOCR ONNX runtime
  - estimates date_range with a rule parser
```

The OpenAI vision metadata extractor implementation remains in the codebase, but the runtime does not select it. `METADATA_EXTRACTOR_BACKEND` is kept only for backward-compatible local env files and does not affect metadata extractor selection.

Local OCR principles:

```text
Trust structured request/UI values and prompt/filename hints first.
Use local OCR only for missing image-derived fields.
When required metadata is still missing, return needs_clarification without running search.
```

Server implementation:

```text
ChartMetadataExtractor
  - fallback extractor used by LocalChartMetadataExtractor
  - request field > filename/prompt hint precedence

OpenAIChartMetadataExtractor
  - not used by the current runtime

LocalChartMetadataExtractor
  - always used by the current runtime
  - fills metadata with request field > filename/prompt hint > OCR result precedence
  - estimates the visible date range by linearly interpolating x-axis tick positions
```

When required metadata is still missing, the server returns `needs_clarification`.

```text
missing_fields:
- symbol
- interval
- date_range
```

## 3. Natural Language Search Intent Resolution

After chart metadata extraction, and before missing-field handling or DB lookup, the server interprets natural-language search intent.

Inputs:

```text
prompt_text
UI/search settings
Spring API context
chart metadata extraction result
```

Outputs:

```text
metadata_overrides
  symbol
  interval
  date_range

filters
  market_types
  timeframe_mode
  symbol_mode
  asset_scope
  instrument_type_scope
  exclude_symbols
  start_time_from
  end_time_to
  min_avg_quote_volume
  min_max_quote_volume
  min_total_quote_volume
  min_volume_spike_ratio

rerank_weights
  price_shape
  candle_shape
  wick
  volume_pattern
  volatility

unsupported_conditions
confidence
```

Server implementation:

```text
HeuristicSearchIntentResolver
  - default
  - not a general natural-language understanding layer
  - only extracts explicit symbol/interval/market/exclude/weight hints

OpenAISearchIntentResolver
  - used when SEARCH_INTENT_RESOLVER_BACKEND=openai
  - sends prompt_text and current metadata/search_options to OpenAI Responses API
  - validates strict JSON schema output and merges only allowed SearchOption values
```

Merge precedence:

```text
explicit request/UI values
-> natural-language intent result
-> server defaults
```

OpenAI output is never used directly as a search execution plan. Only values that pass the server's schema, enum, and range validation are merged into `AnalysisSearchRequest.search_options` and metadata.

When confidence is low, the server does not apply the interpreted values and returns a `low_search_intent_confidence` warning. Unsupported conditions are returned as `unsupported_search_intent` warnings. If the OpenAI call fails, the server keeps the heuristic result and adds `search_intent_interpretation_failed`.

## 4. Query Source Resolution

Once metadata is complete, the server first reads source OHLCV from the database.

```text
symbol + interval + visible_start_time + visible_end_time
-> MarketDataRepository.get_candles()
```

When candles are found:

```text
query_source = db_ohlcv
query_candles = DB candles
```

When candles are missing:

```text
query_source = image_extracted
warning = db_ohlcv_not_found
warning = image_extracted_fallback
```

Then the OpenCV-based image shape extractor runs. The fallback must create normalized structural features, not fabricated absolute OHLC prices.

OpenCV is an optional dependency. When it is not installed, the extractor returns a failure warning and the server falls back to the legacy candle adapter or a structured `not_found` response.

## 5. Image Fallback Shape Extraction

The OpenCV extractor restores the normalized structure required by embedding, not a fake market price history.

Returned unit:

```text
CandleFeaturePoint
- price_level
- signed_body_ratio
- upper_wick_ratio
- lower_wick_ratio
- volume_ratio(optional)
```

Quality fields:

```text
ImageExtractionQuality
- chart_region_detected
- candle_count_estimate
- body_detection_ratio
- wick_detection_ratio
- quality_score
```

If no points are detected, the server stops with `image_candle_extraction_failed`. If quality is low but some points exist, the extractor returns them with a warning, and the search pipeline decides whether to use them for tail patching or full fallback based on the query source situation.

The current first-pass implementation crops the chart region for mobile dark charts, splits green/red candle color masks into target window bins, and creates normalized structure points. Empty bins are interpolated from nearby feature points. Contour-based candle separation remains as a secondary fallback.

When `search_options.window_size` is explicitly provided, image fallback uses that window size. When the request omits window size, the extractor first estimates the visible candle candidate count, then resamples to the nearest supported window size among `12, 24, 48, 72, 96, 120, 144`. Image fallback is therefore no longer fixed to 48 points by default.

Production quality still requires theme-specific color threshold calibration, automatic chart-region detection, indicator/overlay removal, and monochrome candle support.

## 6. Local OCR Metadata Smoke Test

To test only local OpenCV/OCR metadata extraction, install the OCR extra.

```powershell
.venv\Scripts\python.exe -m pip install ".[ocr]"
```

Run the smoke test with one image file.

```powershell
.venv\Scripts\python.exe scripts\local_metadata_smoke.py testImg\testImg1.jpg
```

Observed result for `testImg/testImg1.jpg`:

```text
symbol: GUAUSDT
interval: 1d
date_range: 2026-04-12 09:00 ~ 2026-06-21 09:00 Asia/Seoul
confidence: 0.839
visible_time_ticks:
  - 4-12 09:00
  - 2026-05-1009:00
  - 2026-06-0709:00
```

Endpoint smoke:

```powershell
.venv\Scripts\python.exe scripts\search_endpoint_smoke.py testImg\testImg1.jpg --repository-backend auto --metadata-backend local_ocr --intent-backend heuristic --top-k 3
```

This smoke verifies that the pipeline starts with `query.symbol=GUAUSDT`, `query.interval=1d`, `query.range_start=2026-04-12T09:00:00+09:00`, and `query.range_end=2026-06-21T09:00:00+09:00` without an OpenAI call.

Keep the fallback policy: if OCR confidence is low or any required field among symbol, interval, and date_range is missing, route to the OpenAI backend or ask the user for clarification.

## 7. OpenAI Metadata Smoke Test

To test only OpenAI metadata extraction, set these values in `.env`.

```text
METADATA_EXTRACTOR_BACKEND=openai
OPENAI_API_KEY=...
OPENAI_METADATA_MODEL=gpt-5.5
OPENAI_REQUEST_TIMEOUT_SECONDS=20
```

Run the smoke test with one image file.

```powershell
.venv\Scripts\python.exe scripts\openai_metadata_smoke.py C:\path\to\chart.png
```

The output includes:

```text
symbol
exchange
interval
date_range
chart_type
confidence
uncertain_fields
visible_time_ticks
date_range_is_inferred
date_range_inference_reason
missing_fields
warnings
```

If `missing_fields` is empty, the search pipeline can proceed to DB OHLCV lookup. Warnings such as `low_metadata_confidence`, `partial_date_range`, or `missing_chart_metadata` mean the user should clarify the request or provide a better image/prompt.

Date ranges are the one field where approximate inference is allowed. If the chart interval and at least one x-axis date tick are visible, and candle spacing/count makes the visible range reasonably recoverable, the extractor may estimate `visible_start_time` and `visible_end_time`. In that case it returns `date_range_is_inferred=true` and includes `date_range_inference_reason`.

When the chart image does not explicitly show a timezone, the default timezone is `OPENAI_METADATA_TIMEZONE`. The default is `Asia/Seoul`. Daily candles shown as `09:00` in mobile Binance-style screenshots are interpreted with this default timezone.

## 8. DB OHLCV Coverage Policy

The server does not use `db_ohlcv` source merely because at least one candle was returned. It validates DB candle coverage against the requested range.

Settings:

```text
DB_MIN_COVERAGE_RATIO=0.7
DB_START_TOLERANCE_INTERVALS=2
```

Policy:

```text
DB coverage is at least the configured minimum and tail intervals are missing
-> add db_ohlcv_recent_lag warning
-> extract the missing tail candle structure with the OpenCV image shape extractor
-> append image tail points after DB candle feature points to create the query embedding
-> query_source = db_ohlcv_with_image_tail
-> add image_tail_patched warning

Tail patch fails
-> add image_tail_patch_failed warning
-> query_source = db_ohlcv_with_image_tail
-> return not_found
-> do not reroute to full image_extracted fallback

DB coverage is below the configured minimum, or the starting range exceeds its tolerance
-> add db_ohlcv_partial_coverage warning
-> try image_extracted fallback

No DB candles exist
-> add db_ohlcv_not_found warning
-> try image_extracted fallback
```

In production, market collection may lag behind the submitted chart. When DB coverage remains at or above the configured minimum, the search server extracts the missing tail structure from the submitted image and appends it to the DB-based query feature without applying a separate tail-length limit.

This patch is not handled by immediate exchange API calls on the request path. High request volume would quickly create rate-limit and cost pressure. Exchange API backfill belongs in a separate batch/collection layer; the search-engine request path first uses image-based tail patching.

A test DB missing all May/June data is not treated as recent lag and must not be used as the DB query source. It falls through to full image fallback.

## 9. Fixed Window Feature Creation

DB OHLCV source:

```text
Candle
-> candle_feature_points()
-> build_feature_point_window_feature()
```

Image extracted source:

```text
ImageShapeExtractor.extract_shape_points()
-> build_feature_point_window_feature()
```

MVP embedding v1 uses four values per candle.

```text
price_level
signed_body_ratio
upper_wick_ratio
lower_wick_ratio
```

Supported window sizes:

```text
12
24
48
72
96
120
144
```

## 10. Primary Candidate Search

`fixed_window` uses separate tables per window size.

```text
window_size 12 -> chart_window_feature_fixed_12
window_size 24 -> chart_window_feature_fixed_24
window_size 48 -> chart_window_feature_fixed_48
window_size 72 -> chart_window_feature_fixed_72
window_size 96 -> chart_window_feature_fixed_96
window_size 120 -> chart_window_feature_fixed_120
window_size 144 -> chart_window_feature_fixed_144
```

Search defaults to pgvector L2 distance.

```sql
embedding <-> query_embedding
```

If feature tables are not available yet, the server returns `not_found` with a `feature_table_not_found` warning instead of crashing.

Currently supported metadata filters:

```text
exclude_symbols
market_types
timeframe_mode
symbol_mode
asset_scope
instrument_type_scope
start_time_from
end_time_to
min_avg_quote_volume
min_max_quote_volume
min_total_quote_volume
min_volume_spike_ratio
```

Volume/quote-volume hard filters are applied during primary candidate search from feature-table metadata columns. `quote_volume` is denominated in the market quote asset. Temporal volume-shape similarity is handled in second-stage reranking through `volume_pattern`.

Search-scope filters are applied as candidate restrictions.

```text
symbol_mode = SAME_SYMBOL_ONLY
-> search only candidates with the query symbol

timeframe_mode = EXACT_TIMEFRAME
-> search only candidates with the query interval

timeframe_mode = SAME_TIME_UNIT
-> search only candidates in the same time unit as the query interval

asset_scope = SAME_ASSET_CLASS
-> search only candidates in the query asset class

instrument_type_scope = SAME_INSTRUMENT_TYPE
-> search only candidates in the same market_type family as the query instrument type
```

If required query metadata is missing, the server does not widen to an unrestricted search. It returns `needs_clarification`. The current `SAME_INSTRUMENT_TYPE` implementation applies only when the query instrument type can be derived from `market_types`.

## 11. Second-Stage Reranking

The server fetches source candles for candidates and reranks them.

Default score components:

```text
price_shape
candle_shape
wick
volume_pattern
volatility
```

`db_ohlcv` query source:

```text
price_shape + candle_shape + wick + volume_pattern + volatility
```

`image_extracted` query source:

```text
price_shape + candle_shape + wick
```

`db_ohlcv_with_image_tail` query source:

```text
DB OHLCV feature + recent tail structure extracted from the image
price_shape + candle_shape + wick
```

For image fallback or image tail patching, `volume_pattern` and `volatility` weights are zero because those values are not reliable end to end.

## 12. Response

Successful response:

```text
status = ok
search_profile = fixed_window
query_source = db_ohlcv | db_ohlcv_with_image_tail | image_extracted
query = QuerySummary
results = ranked SearchResult[]
```

When vector data is not available yet:

```text
status = not_found
warning = feature_table_not_found
```

When image fallback also fails:

```text
status = not_found
query_source = image_extracted
warning = image_candle_extraction_failed
```

When recent tail patching fails:

```text
status = not_found
query_source = db_ohlcv_with_image_tail
warning = image_tail_patch_failed
```
