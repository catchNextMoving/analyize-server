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
- request: JSON string
- image: optional image file
```

Search logic does not directly interpret natural language. It always runs from structured `SearchOption` input.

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

The production metadata extractor uses OpenAI Responses API image input and structured output.

Prompt principles:

```text
This image is a cryptocurrency chart screenshot.
Extract symbol, exchange, interval, visible_start_time, visible_end_time,
chart_type, confidence, and uncertain_fields.
Do not guess unknown values. Return null for unknown values.
Return JSON that matches the schema.
```

Server implementation:

```text
ChartMetadataExtractor
  - baseline heuristic extractor
  - request field > filename/prompt hint precedence

OpenAIChartMetadataExtractor
  - used when METADATA_EXTRACTOR_BACKEND=openai
  - converts image_bytes to a data URL
  - parses strict JSON schema output
```

When required metadata is still missing, the server returns `needs_clarification`.

```text
missing_fields:
- symbol
- interval
- date_range
```

## 3. Query Source Resolution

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

## 4. Image Fallback Shape Extraction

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

If quality is insufficient or no points are detected, the server stops with `image_candle_extraction_failed`.

The current first-pass implementation detects body and wick candidates from green/red candle color masks. Production quality still requires chart-region cropping, theme-specific color threshold calibration, and monochrome candle support.

## 5. Fixed Window Feature Creation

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
96
```

## 6. Primary Candidate Search

`fixed_window` uses separate tables per window size.

```text
window_size 12 -> chart_window_feature_fixed_12
window_size 24 -> chart_window_feature_fixed_24
window_size 48 -> chart_window_feature_fixed_48
window_size 96 -> chart_window_feature_fixed_96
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
start_time_from
end_time_to
min_quote_volume        # based on max_quote_volume
min_avg_quote_volume
min_total_quote_volume
```

## 7. Second-Stage Reranking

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

For image fallback, `volume_pattern` and `volatility` weights are zero because those values are not reliable.

## 8. Response

Successful response:

```text
status = ok
search_profile = fixed_window
query_source = db_ohlcv | image_extracted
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
