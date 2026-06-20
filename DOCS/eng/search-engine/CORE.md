# Catchnextmoving Search Engine MVP Design

This document defines how the Search Engine Server should work in the MVP phase. It records implementation-level decisions for request interpretation, chart window feature generation, vector candidate search, metadata filtering, original OHLCV-based reranking, and final response shaping.

Keep this document aligned with the Korean pair document at `DOCS/ko/search-engine/CORE_ko.md`.

Server-internal implementation details for OpenAI metadata extraction, DB-first query source resolution, OpenCV image fallback, and source-aware reranking are tracked in `DOCS/eng/search-engine/PIPELINE.md`.

## Purpose

The Search Engine Server finds structurally similar historical cryptocurrency chart windows based on a user-provided image and natural-language/settings input.

The goal is to help users compare the current market structure with historical analogues. Results must not be presented as direct buy/sell signals.

## 1. Overall Search Structure

Search is processed in two stages.

```text
Stage 1 search:
candidate retrieval using window feature embeddings + pgvector index

Stage 2 search:
reranking after loading original OHLCV for candidate windows
```

Stage 1 search is used to retrieve a broad set of candidates quickly. The final ordering is decided by Stage 2 reranking.

### Search Profiles

Search profiles are managed separately. Do not run strict search as a hidden sub-mode inside `MULTI_SCALE`.

```text
FIXED_WINDOW
- Searches within candle counts similar to the user's attached/query candle count.
- Keeps the existing window_size-based schema as this profile.
- This is strict search for historical patterns with similar time density and progression length.

MULTI_SCALE
- Searches patterns even when the time-axis scale differs.
- Separates raw_window_size from embedding_resolution.
- Uses feature tables, HNSW indexes, and quality evaluation rules separate from FIXED_WINDOW.
```

`SearchOption` must explicitly state which profile to use. The two profiles must not be mixed implicitly in one request. If the user wants both search methods, run them independently and merge or separate the results only at response assembly time.

## 2. MVP Search Scope

The MVP supports the following `interval` values.

```text
1h
4h
1d
3d
1w
```

The `FIXED_WINDOW` profile supports the following `window_size` values.

```text
12
24
48
96
```

Use the following fixed stride per `window_size` in the `FIXED_WINDOW` profile.

```text
window_size 12 -> stride 4
window_size 24 -> stride 8
window_size 48 -> stride 16
window_size 96 -> stride 32
```

`FIXED_WINDOW` resampling rule: choose the closest `window_size` based on the number of candles detected in the user image or the candle count the user wants to search for.

The `MULTI_SCALE` profile does not use this `window_size` directly. It separates the original segment length, `raw_window_size`, from the embedding length, `embedding_resolution`.

## 3. Query Chart Reconstruction From Image

For the MVP, assume that the image displays enough information to identify the chart. The first fields to extract are:

```text
symbol
interval
visible start/end time or displayed date range
```

If `symbol`, `interval`, and date/range information can be recognized from the image, the Search Engine Server should not first estimate price values from pixels. Instead, it should use the metadata read from the image to load concrete original OHLCV candles from the DB and use those candles as the query chart information.

```text
recognize symbol/interval/range from image
-> load original OHLCV for that range from DB
-> use loaded candles as the query chart source
-> map window_size, normalize, generate embedding
```

If required metadata cannot be recognized from the image and cannot be supplied by natural language/settings, the search must not proceed by guessing. Return `needs_clarification` with the missing fields so the Spring API/frontend can ask the user for the required information again.

```text
example missing fields:
symbol
interval
date_range
```

The metadata may be recognized from the image while the DB still has no matching candle data. For example, the symbol may be unsupported or the displayed date/range may not exist in the DB. In that case, DB-backed reconstruction cannot be used, so the system falls back to image-based chart extraction.

```text
recognize symbol/interval/range from image
-> load original OHLCV from DB
-> matching DB data does not exist
-> extract candle count/price shape/body/wick/direction from image pixels
-> continue search with image_extracted source and warning metadata
```

Therefore, query chart information uses the following priority.

```text
1. image/settings metadata + original OHLCV from DB
2. image-based candle structure extraction only when DB data is missing
3. needs_clarification when required metadata is missing
```

## 4. Feature Generation Target

Do not attach the vector index directly to the raw candle table.

```text
Raw OHLCV candles
-> sort by interval
-> apply feature generation policy by search_profile
-> FIXED_WINDOW: split by window_size and move by window_size-specific stride
-> MULTI_SCALE: split by raw_window_size, move by raw_window_size-specific stride, resample to embedding_resolution
-> generate window features
-> store in chart_window_feature
-> create vector index
```

Raw candles are used for reranking and chart reconstruction. The actual search target is `chart_window_feature`.

## 5. Embedding v1 Method

The MVP Stage 1 embedding focuses on price shape and candle structure.

### Price Transform

Use `log price`.

```text
log(close)
```

If typical price is used, use the following value.

```text
typical_price = (high + low + close) / 3
log(typical_price)
```

### Normalization

Use min-max normalization to remove the price scale inside each window.

```text
normalized = (x - min) / (max - min)
```

### Resampling

Map the detected candle count to the closest MVP `window_size`.

```text
Supported window_size:
12, 24, 48, 96
```

Examples:

```text
37 candles detected in the image
-> resample to length 48

82 candles detected in the image
-> resample to length 96
```

DB features are also precomputed using the same `window_size` values.

### FIXED_WINDOW Storage/Index Separation

In the `FIXED_WINDOW` profile, the embedding dimension changes by `window_size`. MVP embedding v1 uses 4 features per candle, so the dimension is calculated as follows.

```text
embedding_dimension = window_size * per_candle_feature_count
per_candle_feature_count = 4

window_size 12 -> 48 dimensions
window_size 24 -> 96 dimensions
window_size 48 -> 192 dimensions
window_size 96 -> 384 dimensions
```

pgvector vector columns and indexes assume a fixed dimension, so embeddings with different `window_size` values should not be mixed into one vector column/index.

The `FIXED_WINDOW` feature storage structure is parent tables by `window_size` plus partitions by `interval`. The existing schema can remain as this profile, but docs and code should clearly mark it as the fixed profile.

```text
chart_window_feature_fixed_12   # parent table, vector(48)
  -> chart_window_feature_fixed_12_1h
  -> chart_window_feature_fixed_12_4h
  -> chart_window_feature_fixed_12_1d

chart_window_feature_fixed_24   # parent table, vector(96)
  -> chart_window_feature_fixed_24_1h
  -> chart_window_feature_fixed_24_4h
  -> chart_window_feature_fixed_24_1d

chart_window_feature_fixed_48   # parent table, vector(192)
  -> chart_window_feature_fixed_48_1h
  -> chart_window_feature_fixed_48_4h
  -> chart_window_feature_fixed_48_1d

chart_window_feature_fixed_96   # parent table, vector(384)
  -> chart_window_feature_fixed_96_1h
  -> chart_window_feature_fixed_96_4h
  -> chart_window_feature_fixed_96_1d
```

After the query `window_size` and `interval` are determined, search only the matching interval partition under the matching parent table. This avoids dimension mismatches and allows search quality and index performance to be tuned separately by window length and interval.

### MULTI_SCALE Storage/Index Separation

`MULTI_SCALE` is a separate profile for time-scale invariant pattern search. In this profile, the original candle segment length and embedding length are separate.

```text
raw_window_size        # actual candle count cut from original OHLCV
embedding_resolution  # resampled length used to build the vector
```

For example, a 48-candle query and a 192-candle candidate may have the same structure, so the 192-candle candidate must be compressible to `embedding_resolution = 48` and compared as a vector with the same dimension.

```text
raw_window_size 48  -> embedding_resolution 48
raw_window_size 96  -> embedding_resolution 48
raw_window_size 192 -> embedding_resolution 48
raw_window_size 384 -> embedding_resolution 48
```

These values are examples only. `MULTI_SCALE` is not a feature that compares only a specific raw window pair, such as a 40-candle query against a 192-candle candidate. Its purpose is to find structurally similar patterns regardless of time-axis length for any query chart.

Actual search runs against the full candidate original-window length list configured in `candidateRawWindowSizes`. This list is not limited to lengths similar to the query; it uses the raw window grid defined by operating policy.

```text
queryRawWindowSize = actual original candle count of the query
candidateRawWindowSizes = full raw_window_size candidate list searched by MULTI_SCALE
embeddingResolution = resampled length used to compare different raw_window_size values in the same vector dimension
```

`MULTI_SCALE` does not reuse `FIXED_WINDOW` tables/indexes. It uses separate feature tables and HNSW indexes. The vector dimension is determined by `embedding_resolution * per_candle_feature_count`.

```text
chart_window_feature_multiscale_er48   # parent table, vector(192)
  -> chart_window_feature_multiscale_er48_1h
  -> chart_window_feature_multiscale_er48_4h
  -> chart_window_feature_multiscale_er48_1d
  -> chart_window_feature_multiscale_er48_3d
  -> chart_window_feature_multiscale_er48_1w
```

Each `MULTI_SCALE` feature row stores at least the following metadata.

```text
search_profile = multi_scale
raw_window_size
embedding_resolution
raw_stride
time_scale_ratio
```

`time_scale_ratio` is the ratio between candidate original length and query original length.

```text
time_scale_ratio = candidate_raw_window_size / query_raw_window_size
```

## 6. Stage 1 Embedding Contents

MVP embedding v1 uses 4 features per candle.

```text
price_level
signed_body_ratio
upper_wick_ratio
lower_wick_ratio
```

### price_level

Represents the overall price shape.

```text
log(close)
```

Or, if typical price is used:

```text
typical_price = (high + low + close) / 3
log(typical_price)
```

Then apply min-max normalization inside the window. This value represents the overall price-flow shape.

### signed_body_ratio

Represents candle body size and bullish/bearish direction together.

```text
signed_body_ratio = (close - open) / (high - low)
```

Positive means bullish, negative means bearish.

```text
large bullish candle -> +0.8
small bullish candle -> +0.2
small bearish candle -> -0.2
large bearish candle -> -0.8
```

### upper_wick_ratio

Represents the upper wick ratio.

```text
upper_wick_ratio = (high - max(open, close)) / (high - low)
```

### lower_wick_ratio

Represents the lower wick ratio.

```text
lower_wick_ratio = (min(open, close) - low) / (high - low)
```

Volume is not included in the Stage 1 embedding for now.

Reasons:

```text
the image may not include a volume area
volume extraction accuracy may be low
embedding dimension and index size would increase
volume can be handled more flexibly in filtering/reranking
```

## 7. Distance Calculation

Use `L2 distance` as the default metric for Stage 1 vector search.

Comparison candidates:

```text
L2 distance
cosine distance
```

For the MVP, use L2 distance as the default and validate quality against exact-search results. Keep cosine distance as a later comparison experiment.

## 8. Vector Index

Start with pgvector.

```text
Use HNSW
Create the actual HNSW index per interval partition
Keep IVFFlat only as an optional comparison experiment
```

Do not create one vector index across the entire parent table. Create a separate HNSW index for each `interval` partition under each profile parent table.

```text
chart_window_feature_fixed_12_1h          -> HNSW index
chart_window_feature_fixed_12_4h          -> HNSW index
chart_window_feature_fixed_12_1d          -> HNSW index
chart_window_feature_multiscale_er48_1h   -> HNSW index
...
```

Stage 1 search is candidate retrieval rather than final ranking, so fetch a generous `topK`.

```text
topK candidates:
experiment between 500 and 3000
```

## 9. Metadata Filter

Handle volume, quote volume, time range, and symbol conditions through metadata filters, not embeddings.

Summary values to store in the feature table:

```text
market_type
symbol
interval
search_profile
window_size              # FIXED_WINDOW
raw_window_size          # MULTI_SCALE
embedding_resolution     # MULTI_SCALE
start_time
end_time
feature_version

price_change_pct
volatility

avg_quote_volume
max_quote_volume
total_quote_volume
volume_spike_ratio
volume_trend_slope
```

Example conditions:

```text
quote volume of at least 10 billion KRW
only the most recent 1 year
exclude specific symbols
only windows with volume spikes
```

## 10. Natural Language / Settings Handling

Natural language and UI settings are converted into a search option object.

`FIXED_WINDOW` example:

```json
{
  "searchProfile": "fixed_window",
  "interval": "1h",
  "windowSize": 48,
  "distanceMetric": "l2",
  "topK": 1500,
  "filters": {
    "minMaxQuoteVolume": 10000000000
  },
  "rerankWeights": {
    "priceShape": 0.3,
    "candleShape": 0.3,
    "wick": 0.2,
    "volumePattern": 0.15,
    "volatility": 0.05
  }
}
```

`MULTI_SCALE` example:

```json
{
  "searchProfile": "multi_scale",
  "interval": "1h",
  "queryRawWindowSize": 40,
  "embeddingResolution": 48,
  "candidateRawWindowSizes": [48, 96, 192, 384],
  "distanceMetric": "l2",
  "topK": 1500,
  "filters": {
    "minMaxQuoteVolume": 10000000000
  },
  "rerankWeights": {
    "priceShape": 0.3,
    "candleShape": 0.25,
    "wick": 0.15,
    "relativeTurningPoint": 0.15,
    "timeScalePenalty": 0.1,
    "volumePattern": 0.05
  }
}
```

The search logic does not process natural language directly. It always runs from the converted `SearchOption`.

## 11. Stage 2 Reranking

Load the original OHLCV for Stage 1 candidates and compare them precisely.

Reranking factors:

```text
price shape similarity
bullish/bearish flow
body ratio
upper/lower wick ratio
long wick position
volatility
volume spike position
volume increase/decrease trend
```

Volume is applied at this stage.

`MULTI_SCALE` reranking additionally considers the time-axis ratio.

```text
candidate_raw_window_size / query_raw_window_size
relative position of major turning points
relative position of long-wick or sharp move events
penalty for excessive compression/expansion
```

## 12. Response Fields

The Search Engine Server response uses the same top-level structure across profiles. Profile-specific values are separated under `query`, `results[].window`, and `results[].scores`.

### Top-level Fields

```text
status
requestId
searchProfile
querySource
query
searchOptions
warnings
missingFields
results
```

Field values:

```text
status:
  ok
  needs_clarification
  invalid_request
  not_found
  failed

searchProfile:
  fixed_window
  multi_scale

querySource:
  db_ohlcv
  db_ohlcv_with_image_tail
  image_extracted
```

`missingFields` is used only when `status` is `needs_clarification`.

```text
missingFields:
  symbol
  interval
  date_range
```

Use the following initial values for `warnings[].code`.

```text
low_image_quality
missing_chart_metadata
db_ohlcv_not_found
db_ohlcv_partial_coverage
db_ohlcv_recent_lag
image_tail_patched
image_tail_patch_failed
image_extracted_fallback
unsupported_symbol
partial_date_range
low_candidate_count
```

### query Fields

```text
symbol
interval
rangeStart
rangeEnd
detectedCandleCount
searchProfile
windowSize              # used by fixed_window
queryRawWindowSize      # used by multi_scale
embeddingResolution     # used by multi_scale
distanceMetric
featureVersion
```

Field values:

```text
interval:
  1h
  4h
  1d
  3d
  1w

distanceMetric:
  l2
  cosine
```

### results[] Fields

```text
rank
symbol
interval
startTime
endTime
window
distance
score
scores
metadata
chartDataRef
explanation
```

`window` stores profile-specific window information.

```text
window.searchProfile:
  fixed_window
  multi_scale

window.windowSize:
  used by fixed_window

window.rawWindowSize:
  used by multi_scale

window.embeddingResolution:
  used by multi_scale

window.timeScaleRatio:
  used by multi_scale
```

`scores` stores reranking sub-scores. The default range is `0.0 ~ 1.0`, where larger means more similar. `timeScalePenalty` is a penalty value, so larger means a stronger penalty.

```text
scores.total
scores.priceShape
scores.candleShape
scores.wick
scores.volatility
scores.volumePattern
scores.relativeTurningPoint      # used by multi_scale
scores.timeScalePenalty          # used by multi_scale
```

`metadata` stores summary values needed for filtering and display.

```text
metadata.marketType
metadata.priceChangePct
metadata.volatility
metadata.avgQuoteVolume
metadata.maxQuoteVolume
metadata.totalQuoteVolume
metadata.volumeSpikeRatio
metadata.volumeTrendSlope
metadata.featureVersion
```

`chartDataRef` is a reference that lets the Spring API load original OHLCV or reconstructed chart data. The Search Engine Server does not always include every raw candle directly in the response.

### Response Example

```json
{
  "status": "ok",
  "requestId": "req_123",
  "searchProfile": "multi_scale",
  "querySource": "db_ohlcv",
  "query": {
    "symbol": "BTCUSDT",
    "interval": "1h",
    "rangeStart": "2026-01-01T00:00:00Z",
    "rangeEnd": "2026-01-02T16:00:00Z",
    "detectedCandleCount": 40,
    "searchProfile": "multi_scale",
    "queryRawWindowSize": 40,
    "embeddingResolution": 48,
    "distanceMetric": "l2",
    "featureVersion": "embedding_v1"
  },
  "warnings": [],
  "missingFields": [],
  "results": [
    {
      "rank": 1,
      "symbol": "ETHUSDT",
      "interval": "1h",
      "startTime": "2024-03-01T00:00:00Z",
      "endTime": "2024-03-09T00:00:00Z",
      "window": {
        "searchProfile": "multi_scale",
        "rawWindowSize": 192,
        "embeddingResolution": 48,
        "timeScaleRatio": 4.8
      },
      "distance": 0.184,
      "score": 0.87,
      "scores": {
        "total": 0.87,
        "priceShape": 0.91,
        "candleShape": 0.84,
        "wick": 0.78,
        "volatility": 0.66,
        "volumePattern": 0.52,
        "relativeTurningPoint": 0.88,
        "timeScalePenalty": 0.12
      },
      "metadata": {
        "marketType": "crypto",
        "priceChangePct": 12.4,
        "volatility": 0.038,
        "avgQuoteVolume": 18000000000,
        "maxQuoteVolume": 44000000000,
        "totalQuoteVolume": 3450000000000,
        "volumeSpikeRatio": 2.7,
        "volumeTrendSlope": 0.18,
        "featureVersion": "embedding_v1"
      },
      "chartDataRef": "ohlcv:ETHUSDT:1h:2024-03-01T00:00:00Z:2024-03-09T00:00:00Z",
      "explanation": "Price shape and relative turning points are similar after time-scale normalization."
    }
  ]
}
```

## 13. Final Pipeline

```text
user image + natural-language/settings input
-> extract symbol/interval/range metadata from the image
-> return needs_clarification if required metadata is missing
-> load original OHLCV for the query range from DB
-> if only the latest 1-2 candles are missing, patch the DB feature with image-extracted tail structure
-> if DB data is missing, fall back to image-based candle count/body/wick/direction extraction
-> determine SearchOption searchProfile
-> FIXED_WINDOW: map detected/loaded candle count to one of 12/24/48/96
-> MULTI_SCALE: separate raw_window_size and embedding_resolution to generate query embedding
-> transform to log price
-> apply min-max normalization
-> generate query embedding
-> create SearchOption
-> run Stage 1 candidate search with the pgvector/HNSW index for the selected searchProfile
-> apply metadata filters
-> load original OHLCV for candidates
-> rerank
-> return final Top N
```

## 14. Future Decisions

```text
whether to use typical price
image metadata OCR/recognition method
quality threshold for image_extracted fallback when DB lookup fails
whether IVFFlat comparison is needed
cosine distance comparison experiment
topK value
reranking score formula
volume filter thresholds
MULTI_SCALE raw_window_size candidate list
MULTI_SCALE embedding_resolution list
how to merge/display FIXED_WINDOW and MULTI_SCALE results
chartDataRef format
```
