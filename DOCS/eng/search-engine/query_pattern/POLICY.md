# Query Pattern Policy

[Documentation map](../INDEX.md) · [End-to-end flow](../PIPELINE.md)

## Query Source Resolution

Once metadata is complete, the server first reads source OHLCV from the database. The lookup requires the catalog-resolved `symbol + exchange + market_type`; it never substitutes another market by symbol-only priority.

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

The splice preserves every DB-derived feature point unchanged. For `N` missing tail intervals, image extraction must provide the point immediately before the missing tail plus the `N` missing points. The predecessor image point is aligned to the last DB point, and each missing image point keeps its price delta from that predecessor after scaling the image price range to the DB price range. Only the `N` missing points are appended. This keeps DB data authoritative while retaining the first missing interval's movement and the rest of the image tail. If either price range is flat, appended price levels remain anchored to the last DB price while the extracted body, wick, and volume ratios are preserved.

The finalized projection is stored with the prepared query. Pure DB and the DB-covered hybrid prefix use absolute OHLC wick extensions; if the visible body-price span is flat, the projection normalizes those extensions against the full OHLC high/low span instead of returning an all-`0.5` line. Ratio-only wick promotion is limited to the image-derived hybrid tail or a full image fallback. `extractionConfidence` is also finalized there: pure DB is `1.0`, hybrid confidence is weighted by DB candle count and image-tail quality, and image fallback uses image-shape quality.

This patch is not handled by immediate exchange API calls on the request path. High request volume would quickly create rate-limit and cost pressure. Exchange API backfill belongs in a separate batch/collection layer; the search-engine request path first uses image-based tail patching.

A test DB missing all May/June data is not treated as recent lag and must not be used as the DB query source. It falls through to full image fallback.


## Display projection

`input_pattern.points` are frontend display data derived from the same query source used by search. A pure database source resamples log-close levels from authoritative OHLCV and includes a wick only when its absolute log-price extension is material relative to the visible body range. If that body range is zero, the full OHLC high/low range becomes the normalization span so real wicks remain visible instead of collapsing every point to `0.5`. When multiple source candles map to one display bin, the largest normalized absolute extension wins; loop order does not choose the displayed direction. A hybrid source applies this authoritative policy to its DB-covered prefix and permits ratio-based wick promotion only in the image-derived tail. An image-fallback source projects the four-channel candle feature. For ratio-based image points, a dominant upper or lower wick reserves headroom or footroom and is included at `1.0` or `0.0`; weaker ratio-only candidates are not promoted, and adjacent bins from the same physical wick collapse to the strongest bin.

[Korean counterpart](../../../ko/search-engine/query_pattern/POLICY_ko.md)
