# Search Query Preparation Policy

[Documentation map](../INDEX.md) · [End-to-end flow](../PIPELINE.md)

## Query Source Resolution

When the asset class is unspecified, an explicit Binance venue or a pair ending in a recognized stablecoin quote (USDT, USDC, FDUSD or BUSD) also permits a supplied instrument or product form to constrain the source market. Explicit non-crypto asset classes retain their own classification.

Once metadata is complete, the server first reads source OHLCV from the database. The lookup requires the catalog-resolved `symbol + exchange + market_type`; it never substitutes another market by symbol-only priority.

A recognized crypto source instrument or product form constrains the source listing independently of candidate market filters. The checkpoint records the market actually resolved. When crypto source classification is absent, one distinct candidate market can supply the legacy hint. The order of multiple candidate markets does not affect source selection.

```text
symbol + exchange + market_type + interval + visible_start_time + visible_end_time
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


Unexpected local-OCR postprocessing or OpenCV shape-heuristic failures are converted at the public extraction boundary into safe fixed warnings. Structured logs record the request ID, failure stage, exception type, and elapsed time without putting raw exception text in the API response.
OpenCV is an optional dependency. When it is not installed, normalized shape extraction returns a fixed failure warning and query preparation returns `needs_clarification` with `missing_fields=["image"]`; no absolute-OHLC image adapter is attempted.


## DB OHLCV Coverage Policy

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

The splice retains the DB prefix and appends exactly the missing tail intervals. Image extraction uses the native bar count up to 144 samples. For longer inputs, it keeps native resolution if the observed grid matches the requested count and at least 92% of its candles are visible. Otherwise the 144-sample image is interpolated on the DB time axis before joining. The preceding image point is anchored to the last DB close. If at least three shared prefix prices have positive correlation with R² of at least 0.8, their fitted slope scales the missing movements into DB log-price units. Otherwise scaling uses the DB and image ranges. A flat range anchors prices at the join. Body, wick and available volume ratios follow the extracted tail.

A DB source must have consecutive open times at the requested interval. A missing interior candle triggers the partial-coverage warning and full-image fallback. A request without a usable image asks for a replacement. Progressive reranking omits raw candles if the sequence has developed an internal gap since preparation.

The finalized projection is stored with the prepared query. Pure DB and the DB-covered hybrid prefix use absolute OHLC wick extensions; if the visible body-price span is flat, the projection normalizes those extensions against the full OHLC high/low span instead of returning an all-`0.5` line. Image wick ratios never create global display extrema. Full image fallback uses measured image-space display levels when available and the close channel otherwise; the hybrid image tail keeps its aligned close levels. `extractionConfidence` is also finalized there: pure DB is `1.0`, hybrid confidence is weighted by DB candle count and image-tail quality, and image fallback uses image-shape quality.

This patch is not handled by immediate exchange API calls on the request path. High request volume would quickly create rate-limit and cost pressure. Exchange API backfill belongs in a separate batch/collection layer; the search-engine request path first uses image-based tail patching.

A test DB missing all May/June data is not treated as recent lag and must not be used as the DB query source. It falls through to full image fallback.


For an image-only query with a different number of visible candles than embedding samples, the close channel uses the range of all observed closes before linear resampling. This requires a complete regular candle sequence, agreement with the resolved candle count, and at least three pixels between candle centers. The resulting feature uses the selected embedding size.

## Display projection

`input_pattern.points` are frontend display data derived from the same query source used by search. A pure database source resamples log-close levels from authoritative OHLCV and includes a wick only when its absolute log-price extension is material relative to the visible body range. If that body range is zero, the full OHLC high/low range becomes the normalization span so real wicks remain visible instead of collapsing every point to `0.5`. When multiple source candles map to one display bin, the largest normalized absolute extension wins; loop order does not choose the displayed direction. A hybrid source applies this authoritative policy to its DB-covered prefix and retains aligned close levels in its image tail. For full image fallback, the regular candle sequence carries optional measured display levels separately from its four search channels. A wick is included only at its observed y coordinate when its extension reaches 5% of the detected panel height. Display levels are linearly resampled and min-max normalized without reserved headroom or forced extrema. Strategies without that measured geometry display the close channel unchanged. Ratio dominance alone cannot locate a wick's price. These display-only values do not enter the search vector or change the checkpoint schema.

[Korean counterpart](../../../ko/search-engine/query_preparation/POLICY_ko.md)

A complete, usable image-only lattice also retains the measured open, high, low and close when it has 12–512 candles, at least 3 pixels between centers and at least 32 pixels of vertical price range. The detector inverts screen y coordinates and scales all four traces together. Both measured and resolved candle counts must agree. The resolved count can come from the same pixel observations.

For a lattice with gaps the extractor can also keep compact OHLC observations and a time-slot mask. Each endpoint can lose at most three unsupported slots. At least 16 candles, 85% coverage before trimming, and at least one observation in each of eight time bins are required. A recovered thin doji needs an isolated body and centered wick on both sides. Other missing interior prices stay unobserved.
