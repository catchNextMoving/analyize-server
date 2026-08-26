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
5m
15m
30m
1h
4h
1d
3d
1w
```

Short intervals `5m`, `15m`, and `30m` are limited to Binance `BTCUSDT` and `ETHUSDT`, covering both `SPOT` and `USD_M_FUTURES` products.

The `FIXED_WINDOW` profile supports the following `window_size` values.

```text
12
24
48
72
96
120
144
```

Use the following fixed stride per `window_size` in the `FIXED_WINDOW` profile.

```text
window_size 12 -> stride 4
window_size 24 -> stride 8
window_size 48 -> stride 12
window_size 72 -> stride 12
window_size 96 -> stride 12
window_size 120 -> stride 12
window_size 144 -> stride 12
```

`FIXED_WINDOW` resampling rule: choose the closest `window_size` from the candle count detected in the attached chart or loaded from its resolved DB range.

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
12, 24, 48, 72, 96, 120, 144
```

Examples:

```text
37 candles detected in the image
-> resample to length 48

82 candles detected in the image
-> resample to length 72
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
window_size 72 -> 288 dimensions
window_size 96 -> 384 dimensions
window_size 120 -> 480 dimensions
window_size 144 -> 576 dimensions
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

chart_window_feature_fixed_72   # parent table, vector(288)
  -> chart_window_feature_fixed_72_1h
  -> chart_window_feature_fixed_72_4h
  -> chart_window_feature_fixed_72_1d

chart_window_feature_fixed_96   # parent table, vector(384)
  -> chart_window_feature_fixed_96_1h
  -> chart_window_feature_fixed_96_4h
  -> chart_window_feature_fixed_96_1d

chart_window_feature_fixed_120  # parent table, vector(480)
  -> chart_window_feature_fixed_120_1h
  -> chart_window_feature_fixed_120_4h
  -> chart_window_feature_fixed_120_1d

chart_window_feature_fixed_144  # parent table, vector(576)
  -> chart_window_feature_fixed_144_1h
  -> chart_window_feature_fixed_144_4h
  -> chart_window_feature_fixed_144_1d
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

Actual search runs against the full candidate original-window length list configured in `candidate_raw_window_sizes`. This list is not limited to lengths similar to the query; it uses the raw window grid defined by operating policy.

```text
query_raw_window_size = actual original candle count of the query
candidate_raw_window_sizes = full raw_window_size candidate list searched by MULTI_SCALE
embedding_resolution = resampled length used to compare different raw_window_size values in the same vector dimension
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

External `top_k` is the final result count. Because stage 1 retrieves candidates, the server fetches ten times that number internally.

```text
internal candidate pool:
top_k * 10
```

Here, `pool` means the ranked collection of candidate candle windows prepared for reranking; it is unrelated to a thread or worker pool. Only candidates backed by a complete DB OHLCV window count toward this target. When an incomplete window is excluded, the repository continues with the next ranked feature rows until the target count is filled or no candidates remain.

## 9. Metadata Filter

Handle time range, market type, symbol, and volume/quote-volume conditions through metadata filters, not embeddings.

Volume/quote-volume hard filters are applied during primary candidate search from feature-table metadata. Temporal volume-shape similarity is not a hard filter; it is handled by second-stage DB OHLCV reranking through the `volume_pattern` score.

Frontend search-scope settings are also metadata filters. `symbol_mode=SAME_SYMBOL_ONLY` keeps only candidates with the query symbol, `timeframe_mode=EXACT_TIMEFRAME` keeps only the same interval, and `timeframe_mode=SAME_TIME_UNIT` keeps only the same time unit. `instrument_type_scope=SAME_INSTRUMENT_TYPE` keeps the same spot/futures family when the query instrument type is known. If required query metadata is missing, the server returns `needs_clarification` instead of widening to an unrestricted search.

Summary values to store in the feature table:

```text
market_type
symbol
interval
timeframe_mode
symbol_mode
asset_scope
instrument_type_scope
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

MVP candidate-search condition examples:

```text
only the most recent 1 year
exclude specific symbols
search USD_M_FUTURES only
average quote volume >= 1,000,000
total window quote volume >= 10,000,000
volume spike ratio >= 2.0
```

`quote_volume` is denominated in the market quote asset. For example, `BTCUSDT` is USDT-denominated; KRW-denominated natural-language amounts require a separate FX conversion policy.

## 10. Natural Language / Settings Handling

User input is not only a chart image. It also includes the natural-language prompt, UI settings, and context known by the Spring API. The core search logic in the Search Engine Server does not use natural language as direct execution criteria. An input-interpretation stage first converts natural language, settings, and context into normalized `SearchOption` values and supplemental metadata. The rest of the search pipeline runs only from those structured values.

Responsibilities of the input-interpretation stage:

```text
chart image
prompt_text
UI/search settings
Spring API context
-> supplement symbol / interval / date_range
-> determine search_profile / window_size / top_k
-> extract hard filter conditions
-> determine reranking intent and score weights
-> create or supplement AnalysisSearchRequest.search_options
```

Natural-language conditions are separated into two categories.

```text
hard filters
  Explicit conditions that can safely remove candidates.
  Examples: only a specific market_type, exclude symbols, only the most recent 1 year, quote-volume floor, volume-spike floor.
  These are applied through feature-table metadata columns or candidate-metadata SQL conditions.

reranking intent / weights
  Preferences that should influence final ordering rather than remove candidates.
  Examples: price shape is important, wick position is important, volume shape should be similar, volatility should be similar.
  These are reflected through second-stage reranking score component weights.
```

Examples:

```text
"Find only windows where quote volume exploded"
-> hard filter: min_total_quote_volume or min_volume_spike_ratio

"Find windows with a similar volume shape too"
-> increase rerank_weights.volume_pattern

"Find windows that rose similarly with a volume spike at the end"
-> hard filter: min_volume_spike_ratio
-> reranking intent: increase price_shape + volume_pattern + volatility weights

"Search only the last 1 year and exclude BTC"
-> hard filter: start_time_from, exclude_symbols
```

In the current MVP implementation, volume/quote-volume hard filters are supported as `min_avg_quote_volume`, `min_max_quote_volume`, `min_total_quote_volume`, and `min_volume_spike_ratio`. `volume_trend_slope` remains result metadata and a future refinement candidate. Temporal volume-shape similarity is handled by `volume_pattern` reranking.

`FIXED_WINDOW` example:

```json
{
  "search_profile": "fixed_window",
  "interval": "1h",
  "window_size": 48,
  "distance_metric": "l2",
  "top_k": 20,
  "filters": {
    "market_types": ["USD_M_FUTURES"],
    "timeframe_mode": "ANY_TIMEFRAME",
    "symbol_mode": "ANY_SYMBOL",
    "asset_scope": "ANY_ASSET_CLASS",
    "instrument_type_scope": "ANY",
    "exclude_symbols": [],
    "min_avg_quote_volume": null,
    "min_max_quote_volume": null,
    "min_total_quote_volume": null,
    "min_volume_spike_ratio": null
  },
  "rerank_weights": {
    "price_shape": 0.3,
    "candle_shape": 0.3,
    "wick": 0.2,
    "volume_pattern": 0.15,
    "volatility": 0.05
  }
}
```

`MULTI_SCALE` example:

```json
{
  "search_profile": "multi_scale",
  "interval": "1h",
  "query_raw_window_size": 40,
  "embedding_resolution": 48,
  "candidate_raw_window_sizes": [48, 96, 192, 384],
  "distance_metric": "l2",
  "top_k": 20,
  "filters": {
    "market_types": ["USD_M_FUTURES"],
    "timeframe_mode": "ANY_TIMEFRAME",
    "symbol_mode": "ANY_SYMBOL",
    "asset_scope": "ANY_ASSET_CLASS",
    "instrument_type_scope": "ANY",
    "exclude_symbols": [],
    "min_avg_quote_volume": null,
    "min_max_quote_volume": null,
    "min_total_quote_volume": null,
    "min_volume_spike_ratio": null
  },
  "rerank_weights": {
    "price_shape": 0.3,
    "candle_shape": 0.25,
    "wick": 0.15,
    "relative_turning_point": 0.15,
    "time_scale_penalty": 0.1,
    "volume_pattern": 0.05
  }
}
```

The request-resolution stage may interpret `prompt_text` with the configured heuristic or OpenAI resolver. Candidate search and ranking never consume raw natural language; they run only from the resolved metadata and effective `SearchOptions`.

## 11. Stage 2 Reranking

Load the original OHLCV for Stage 1 candidates and compare them precisely.

A candidate is eligible for reranking only when its raw candle count exactly matches `window_size` and its open times form a contiguous series for the candidate interval. Incomplete or discontinuous windows are excluded and recorded in structured logs. Stage 1 ties prefer the requested interval and then stable candidate keys; exact final-score and vector-distance ties preserve that repository order.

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

`quote_volume` preserves the distinction between missing data and a real zero. It never falls back to base-asset `volume` because the units differ. If either side lacks quote-volume data, the `volume_pattern` component is disabled for that comparison.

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
request_id
search_profile
query_source
query
search_options
warnings
missing_fields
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

search_profile:
  fixed_window
  multi_scale

query_source:
  db_ohlcv
  db_ohlcv_with_image_tail
  image_extracted
```

The progressive response exposes frontend-facing provenance as `input_pattern.extractionMethod`. It maps the `query_source` values above to `database`, `database_with_image_tail`, and `image_fallback` respectively. `input_pattern.extractionConfidence` describes the prepared pattern: pure DB is `1.0`, hybrid confidence is weighted by DB candle count and image-tail quality, and image fallback uses image-shape quality. Source OCR confidence remains separate in `input_pattern.sourceChart.confidence`. Display projection is also source-aware: absolute OHLC wick extensions govern DB-covered points, with the full OHLC range used when the body-price span is flat, while ratio-based wick promotion is restricted to image-derived points.

`missing_fields` is used only when `status` is `needs_clarification`.

```text
missing_fields:
  symbol
  interval
  date_range
```

Use the following initial values for `warnings[].code`.

```text
low_image_quality
missing_chart_metadata
metadata_extraction_failed
low_metadata_confidence
partial_date_range
invalid_search_option
search_intent_interpretation_failed
low_search_intent_confidence
unsupported_search_intent
market_data_lookup_failed
market_symbol_lookup_failed
db_ohlcv_not_found
db_ohlcv_partial_coverage
db_ohlcv_recent_lag
image_extracted_fallback
image_tail_patched
image_tail_patch_failed
image_candle_extraction_failed
unsupported_symbol
feature_table_not_found
candidate_search_failed
ranking_failed
low_candidate_count
development_adapter
```

### query Fields

```text
symbol
interval
range_start
range_end
detected_candle_count
search_profile
window_size             # used by fixed_window
query_raw_window_size   # used by multi_scale
embedding_resolution    # used by multi_scale
distance_metric
feature_version
```

Field values:

```text
interval:
  5m
  15m
  30m
  1h
  4h
  1d
  3d
  1w

distance_metric:
  l2
  cosine
```

### results[] Fields

```text
rank
symbol
interval
start_time
end_time
window
distance
score
scores
metadata
chart_data_ref
explanation
```

`window` stores profile-specific window information.

```text
window.search_profile:
  fixed_window
  multi_scale

window.window_size:
  used by fixed_window

window.raw_window_size:
  used by multi_scale

window.embedding_resolution:
  used by multi_scale

window.time_scale_ratio:
  used by multi_scale
```

`scores` stores reranking sub-scores. The default range is `0.0 ~ 1.0`, where larger means more similar. `time_scale_penalty` is a penalty value, so larger means a stronger penalty.

```text
scores.total
scores.price_shape
scores.candle_shape
scores.wick
scores.volatility
scores.volume_pattern
scores.relative_turning_point    # used by multi_scale
scores.time_scale_penalty        # used by multi_scale
```

`metadata` stores summary values needed for filtering and display.

```text
metadata.market_type
metadata.price_change_pct
metadata.volatility
metadata.avg_quote_volume
metadata.max_quote_volume
metadata.total_quote_volume
metadata.volume_spike_ratio
metadata.volume_trend_slope
metadata.feature_version
```

`chart_data_ref` is a reference that lets the Spring API load original OHLCV or reconstructed chart data. The Search Engine Server does not always include every raw candle directly in the response.

### Response Example

```json
{
  "status": "ok",
  "request_id": "req_123",
  "search_profile": "multi_scale",
  "query_source": "db_ohlcv",
  "query": {
    "symbol": "BTCUSDT",
    "interval": "1h",
    "range_start": "2026-01-01T00:00:00Z",
    "range_end": "2026-01-02T16:00:00Z",
    "detected_candle_count": 40,
    "search_profile": "multi_scale",
    "query_raw_window_size": 40,
    "embedding_resolution": 48,
    "distance_metric": "l2",
    "feature_version": "chart-window-v1"
  },
  "warnings": [],
  "missing_fields": [],
  "results": [
    {
      "rank": 1,
      "symbol": "ETHUSDT",
      "interval": "1h",
      "start_time": "2024-03-01T00:00:00Z",
      "end_time": "2024-03-09T00:00:00Z",
      "window": {
        "search_profile": "multi_scale",
        "raw_window_size": 192,
        "embedding_resolution": 48,
        "time_scale_ratio": 4.8
      },
      "distance": 0.184,
      "score": 0.87,
      "scores": {
        "total": 0.87,
        "price_shape": 0.91,
        "candle_shape": 0.84,
        "wick": 0.78,
        "volatility": 0.66,
        "volume_pattern": 0.52,
        "relative_turning_point": 0.88,
        "time_scale_penalty": 0.12
      },
      "metadata": {
        "market_type": "crypto",
        "price_change_pct": 12.4,
        "volatility": 0.038,
        "avg_quote_volume": 18000000000,
        "max_quote_volume": 44000000000,
        "total_quote_volume": 3450000000000,
        "volume_spike_ratio": 2.7,
        "volume_trend_slope": 0.18,
        "feature_version": "chart-window-v1"
      },
      "chart_data_ref": "ohlcv:ETHUSDT:1h:2024-03-01T00:00:00Z:2024-03-09T00:00:00Z",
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
-> when DB coverage meets the minimum threshold, patch the DB feature with image-extracted tail structure without a missing-count limit
-> if DB data is missing, fall back to image-based candle count/body/wick/direction extraction
-> determine SearchOption search_profile
-> FIXED_WINDOW: map detected/loaded candle count to one of 12/24/48/72/96/120/144
-> MULTI_SCALE: separate raw_window_size and embedding_resolution to generate query embedding
-> transform to log price
-> apply min-max normalization
-> generate query embedding
-> create SearchOption
-> run Stage 1 candidate search with the pgvector/HNSW index for the selected search_profile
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
top_k value
reranking score formula
volume reranking formula
MULTI_SCALE raw_window_size candidate list
MULTI_SCALE embedding_resolution list
how to merge/display FIXED_WINDOW and MULTI_SCALE results
chart_data_ref format
```
