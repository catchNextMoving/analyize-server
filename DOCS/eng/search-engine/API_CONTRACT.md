# Search Engine API Contract

This document defines the API contract that the Spring API server and frontend should target when calling the FastAPI Search Engine Server.

The server is an internal service. Authentication, authorization, payment, chat persistence, attachment ownership, and user-visible history are owned by the Spring API server.

## 1. Endpoints

```text
POST /api/v1/searches
Content-Type: multipart/form-data

parts:
- request: application/json part, AnalysisSearchRequest JSON
- image: optional chart image file, image/jpeg or image/png
```

Use this endpoint for normal image search requests.

The `image` part must not exceed 8 MiB (8,388,608 bytes), 12,000,000 decoded pixels, or 4,096 pixels on either side. The whole multipart request is streamed through a limit of the configured image maximum plus 1 MiB of multipart overhead; it is not copied into one raw body buffer. Oversized body, image bytes, or dimensions return HTTP `413` with `MULTIPART_BODY_TOO_LARGE`, `IMAGE_TOO_LARGE`, or `IMAGE_DIMENSIONS_TOO_LARGE`.

Image magic bytes are authoritative. Only PNG and JPEG signatures are accepted. A missing MIME or `application/octet-stream` is allowed when the signature is valid; an explicit MIME that conflicts with the signature returns `400 IMAGE_CONTENT_TYPE_MISMATCH`. Unsupported or malformed image headers return `400 UNSUPPORTED_IMAGE_FORMAT` or `INVALID_IMAGE`.

The server uses Starlette's standard RFC-aware multipart parser only. `request` may be a normal UTF-8 form field or an `application/json` file part and must pass `AnalysisSearchRequest` validation. Raw boundary scanning and legacy part-name recovery are not supported. Missing, duplicate, unknown, malformed, oversized, or wrongly typed parts return structured `400`/`413`/`415` details such as `missing_request_part`, `duplicate_image_part`, `unknown_multipart_part`, `malformed_multipart`, or `unsupported_media_type`.

Progressive chart search integrations should prefer the staged endpoints below.

```text
POST /api/v1/searches/input-pattern
Content-Type: multipart/form-data

parts:
- request: application/json part, AnalysisSearchRequest JSON
- image: optional chart image file, image/jpeg or image/png
```

This endpoint creates display-oriented `input_pattern`, search-resume `search_context`, and the applied `effective_search_options` plus hash from the submitted image and request. Spring stores `input_pattern` as `contentJson.inputPattern` on the ASSISTANT message and uses it for SSE/polling snapshots. `search_context` is not display data; it is an internal payload to persist and send back to `/searches/results`.

```text
POST /api/v1/searches/results
Content-Type: application/json

body:
- SearchResultsRequest
```

This endpoint receives `input_pattern`, `search_context`, and `search_options`, then returns the final `result_set`. Spring appends it to the same ASSISTANT message as `contentJson.resultSet`.

```text
POST /api/v1/analysis/search
Content-Type: application/json

body:
- AnalysisSearchRequest
```

Use this endpoint only for internal tests or server-to-server calls where chart metadata is already structured.

`GET /api/v1/health` is the liveness endpoint and returns typed service, environment, and application-version data. `GET /api/v1/health/readiness` checks every configured PostgreSQL and idempotency Redis dependency. It returns `200` only when all configured dependencies respond and `503` with `database=unreachable` or `redis=unreachable` otherwise. Browser clients do not call this internal service directly, so the application does not install CORS middleware.

## 2. Request JSON

Minimum image request:

```json
{
  "request_id": "req-001",
  "thread_id": "thread-001",
  "user_message_id": "message-001",
  "image_ref": "spring-managed-attachment-id",
  "prompt_text": "Find historically similar chart windows.",
  "search_options": {
    "search_profile": "fixed_window",
    "distance_metric": "l2",
    "top_k": 20,
    "filters": {
      "market_types": [],
      "timeframe_mode": "ANY_TIMEFRAME",
      "symbol_mode": "ANY_SYMBOL",
      "asset_scope": "ANY_ASSET_CLASS",
      "instrument_type_scope": "ANY",
      "product_form_scope": "ANY",
      "start_time_from": null,
      "end_time_to": null,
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
}
```

Structured metadata may be provided by Spring when already known:

```json
{
  "request_id": "req-002",
  "symbol": "GUAUSDT",
  "interval": "1d",
  "date_range": {
    "start_time": "2026-04-12T09:00:00+09:00",
    "end_time": "2026-06-20T09:00:00+09:00"
  },
  "search_options": {
    "search_profile": "fixed_window",
    "distance_metric": "l2",
    "top_k": 10
  }
}
```

Request field rules:

```text
request_id       required, trimmed non-empty string
search_profile   required for search; MVP supports fixed_window only
distance_metric  MVP supports l2 only; cosine returns invalid_request
window_size      rejected in initial AnalysisSearchRequest payloads (/analysis/search, /searches, /input-pattern); derived from the chart and returned in query, search_context, and effective_search_options
top_k            final result count, one of 10, 20, or 30; the valid stage-1 candidate target is top_k * 10 (100, 200, or 300)
symbol           optional if metadata extraction can find it from image
interval         optional if metadata extraction can find it from image; supported values are 5m, 15m, 30m, 1h, 4h, 1d, 3d, 1w
date_range       optional if metadata extraction can infer it from image ticks
```

Unknown fields are rejected at every request nesting level. JSON endpoints use FastAPI validation and return HTTP 422; multipart endpoints wrap an invalid `request` part as HTTP 400 `invalid_request_json`. Datetimes must include a timezone offset, are normalized to UTC internally, and an end time must be later than its start time. Numeric search values must be finite; rerank weights must be non-negative with at least one positive weight.

Intervals `5m`, `15m`, and `30m` support only Binance `BTCUSDT` and `ETHUSDT` for `SPOT` and `USD_M_FUTURES`.

## 3. Search Filters

Currently supported filters:

```text
market_types            uppercase market types, such as USD_M_FUTURES or SPOT
timeframe_mode          ANY_TIMEFRAME, EXACT_TIMEFRAME, SAME_TIME_UNIT
symbol_mode             ANY_SYMBOL, SAME_SYMBOL_ONLY
asset_scope             ANY_ASSET_CLASS, SAME_ASSET_CLASS
instrument_type_scope   ANY, SAME_INSTRUMENT_TYPE
product_form_scope      ANY, SAME_PRODUCT_FORM
start_time_from         candidate window_start_time must be >= this timestamp
end_time_to             candidate window_end_time must be <= this timestamp
exclude_symbols         uppercase symbols to exclude from candidates
min_avg_quote_volume    lower bound for candidate-window average quote volume
min_max_quote_volume    lower bound for candidate-window maximum quote volume
min_total_quote_volume  lower bound for candidate-window total quote volume
min_volume_spike_ratio  lower bound for candidate-window volume spike ratio
```

Volume/quote-volume hard filters are applied during primary candidate search from feature-table metadata. `quote_volume` is denominated in the market quote asset. For example, `BTCUSDT` is USDT-denominated; KRW-denominated natural-language amounts require a separate FX conversion policy.

Temporal volume-shape similarity is not a hard filter. It is handled by second-stage reranking through the `volume_pattern` score.

Search-scope filter handling:

```text
timeframe_mode = ANY_TIMEFRAME
  Search candidates across all supported intervals.

timeframe_mode = EXACT_TIMEFRAME
  Search only candidates with the same interval as the query chart.

timeframe_mode = SAME_TIME_UNIT
  Search only candidates with the same time unit as the query chart. 5m/15m/30m are minute, 1h/4h are hour, 1d/3d are day, and 1w is week.

symbol_mode = SAME_SYMBOL_ONLY
  Search only candidates whose symbol matches the symbol identified from the query chart.

asset_scope = SAME_ASSET_CLASS
  Search only candidates in the same asset class as the query chart. The current corpus is crypto, so crypto queries are treated as already constrained to the same asset class.

instrument_type_scope = SAME_INSTRUMENT_TYPE
  Search only candidates with the exact instrument type, such as common_stock, spot_pair, or perpetual_future.

product_form_scope = SAME_PRODUCT_FORM
  Search candidates in the same coarse cash/derivative family. A common stock and a cryptocurrency spot pair are both cash products and may match when asset_scope is ANY_ASSET_CLASS. A perpetual future is a derivative and is excluded from that search.
```

`assetClass`, `instrumentType`, and `productForm` are independent axes. `equity/common_stock/cash`, `crypto/spot_pair/cash`, and `crypto/perpetual_future/derivative` are representative combinations.

If metadata required for a selected restriction cannot be identified, the server must not silently widen to an unrestricted search. It returns `needs_clarification` with `missing_fields`. For example, `SAME_SYMBOL_ONLY` without a symbol asks for `symbol`, `SAME_INSTRUMENT_TYPE` without an exact type asks for `instrument_type`, and `SAME_PRODUCT_FORM` without cash/derivative classification asks for `product_form`.

Spring and frontend should treat these names and meanings as stable for MVP integration.

## 4. Response Shape

Common response:

```json
{
  "status": "ok",
  "request_id": "req-002",
  "search_profile": "fixed_window",
  "query_source": "image_extracted",
  "query": {
    "symbol": "GUAUSDT",
    "interval": "1d",
    "range_start": "2026-04-12T09:00:00+09:00",
    "range_end": "2026-06-20T09:00:00+09:00",
    "detected_candle_count": 48,
    "search_profile": "fixed_window",
    "window_size": 48,
    "distance_metric": "l2",
    "feature_version": "chart-window-v1"
  },
  "search_options": {
    "search_profile": "fixed_window",
    "window_size": 48,
    "distance_metric": "l2",
    "top_k": 10
  },
  "warnings": [],
  "missing_fields": [],
  "results": [],
  "input_pattern": {},
  "search_context": {},
  "result_set": {}
}
```

`input_pattern`, `search_context`, and `result_set` are optional fields for progressive integration. Existing clients may continue to use `query` and `results`.

Input pattern response:

```json
{
  "status": "ok",
  "request_id": "123",
  "input_pattern": {
    "assetClass": "crypto",
    "market": "BINANCE_USDT_FUTURES",
    "symbol": "BTCUSDT",
    "exchange": "BINANCE",
    "timeframe": "1h",
    "instrumentType": "perpetual_future",
    "productForm": "derivative",
    "dataProvider": "binance",
    "pointCount": 48,
    "extractionConfidence": 1.0,
    "extractionMethod": "database",
    "points": [
      { "x": 0, "y": 0.0 },
      { "x": 1, "y": 0.04 }
    ]
  },
  "search_context": {
    "request_id": "123",
    "symbol": "BTCUSDT",
    "timeframe": "1h",
    "market_type": "USD_M_FUTURES",
    "rangeStart": "2024-01-01T00:00:00Z",
    "rangeEnd": "2024-01-03T00:00:00Z",
    "querySource": "db_ohlcv",
    "searchProfile": "fixed_window",
    "windowSize": 48,
    "distanceMetric": "l2",
    "featureVersion": "chart-window-v1",
    "contextSchemaVersion": "chart-search-context-v1",
    "effectiveSearchOptionsHash": "sha256...",
    "featureVector": [0.0, 0.12, 0.04, 0.05]
  },
  "effective_search_options": {
    "search_profile": "fixed_window",
    "window_size": 48,
    "distance_metric": "l2",
    "top_k": 20,
    "filters": {
      "market_types": ["USD_M_FUTURES"],
      "timeframe_mode": "any_timeframe",
      "symbol_mode": "any_symbol",
      "asset_scope": "any_asset_class",
      "instrument_type_scope": "any",
      "product_form_scope": "any",
      "start_time_from": null,
      "end_time_to": null,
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
  },
  "effective_search_options_hash": "sha256...",
  "warnings": [],
  "missing_fields": []
}
```

The `featureVector` array is abbreviated in this example. Its actual length is exactly `windowSize * 4` (192 values for window size 48), and response/request validation enforces that dimension.

`input_pattern.points` are frontend display data derived from the same query source used by search. A pure database source resamples log-close levels from authoritative OHLCV and includes a wick only when its absolute log-price extension is material relative to the visible body range. If that body range is zero, the full OHLC high/low range becomes the normalization span so real wicks remain visible instead of collapsing every point to `0.5`. When multiple source candles map to one display bin, the largest normalized absolute extension wins; loop order does not choose the displayed direction. A hybrid source applies this authoritative policy to its DB-covered prefix and permits ratio-based wick promotion only in the image-derived tail. An image-fallback source projects the four-channel candle feature. For ratio-based image points, a dominant upper or lower wick reserves headroom or footroom and is included at `1.0` or `0.0`; weaker ratio-only candidates are not promoted, and adjacent bins from the same physical wick collapse to the strongest bin. `search_context` is required for `/searches/results`; the server uses its complete `featureVector`, including body and wick channels. Spring passes the `/input-pattern` `effective_search_options` back as `search_options` unchanged. A single typed progressive-contract validator evaluates request/context invariants; HTTP and domain layers only map its result to their respective response formats. V2 returns HTTP 409 `SEARCH_OPTIONS_MISMATCH` for canonical options-hash mismatch and `FEATURE_VERSION_MISMATCH` or `CONTEXT_SCHEMA_VERSION_MISMATCH` for unsupported versions.

`input_pattern.extractionMethod` is the frontend-facing data provenance field. New clients should use it to show whether the pattern came from stored DB candles, DB candles with an image tail, or image fallback. `input_pattern.extractionConfidence` measures confidence in the resulting pattern: it is `1.0` for a pure authoritative DB pattern, the DB/image-quality weighted value for a hybrid pattern, and the image shape quality score for normal image fallback. Metadata OCR confidence remains separately available as `input_pattern.sourceChart.confidence`; it does not lower a successfully reconstructed DB pattern. The existing internal search contract, `search_context.querySource`, remains unchanged.

`assetClass`, `market`, `exchange`, `instrumentType`, and `listingId` are resolved from the `market_symbol` catalog when possible. For example, even when the image source is TradingView, `BTCUSDT` resolves to the Binance crypto catalog market and returns `assetClass=crypto`, `exchange=BINANCE`. Base-only symbols such as `BTC` are normalized from catalog candidates. Without an explicit hint, quote priority is `USDT > USDC > USD > FDUSD > BUSD > BTC > ETH`. Catalog `exchange` and `market_type` values are nullable for external instruments. The resolver preserves unresolved values instead of inventing a Binance identity; the Binance fallback is applied only when the symbol itself provides a recognized cryptocurrency market identity.

Search results response:

```json
{
  "status": "ok",
  "request_id": "123",
  "result_set": {
    "status": "succeeded",
    "resultCount": 20,
    "chartPreviewLimit": 4,
    "results": [
      {
        "rank": 1,
        "similarityScore": 0.38,
        "candidateListing": {
          "listingId": "binance-perp-btcusdt",
          "symbol": "BTCUSDT",
          "displayName": "BTCUSDT",
          "assetClass": "crypto",
          "exchange": "BINANCE",
          "marketType": "USD_M_FUTURES",
          "instrumentType": "perpetual_future",
          "productForm": "derivative",
          "dataProvider": "binance",
          "currency": null
        },
        "chartTarget": {
          "listingId": "binance-perp-btcusdt",
          "timeframe": "1h",
          "startTime": 1704067200,
          "endTime": 1704240000,
          "highlightStartTime": 1704067200,
          "highlightEndTime": 1704240000
        },
        "window": {
          "startTime": 1704067200,
          "endTime": 1704240000
        }
      }
    ]
  },
  "warnings": [],
  "missing_fields": []
}
```

`listingId` uses the Spring market catalog format, such as `binance-perp-btcusdt`. The current mapping is `USD_M_FUTURES -> perp`, `SPOT -> spot`, and `COIN_M_FUTURES -> coinm-perp`.

Zero-result progressive responses are not treated as failures:

```json
{
  "status": "ok",
  "request_id": "123",
  "result_set": {
    "status": "not_found",
    "resultCount": 0,
    "chartPreviewLimit": 4,
    "results": []
  },
  "warnings": []
}
```

`feature_version` must match the DB feature table version. V2 progressive requests reject a stale or incompatible `search_context.featureVersion` with HTTP 409 `FEATURE_VERSION_MISMATCH` before candidate search. The current version is:

```text
chart-window-v1
```

## Progressive V2 Idempotency Contract

The two stages require `chart-search:{requestId}:input-pattern` and `chart-search:{requestId}:results` Idempotency-Key values. Redis atomically claims `IN_PROGRESS` before work and keeps completed HTTP 200 JSON for one hour. Concurrent duplicates return HTTP 409 `REQUEST_IN_PROGRESS`, key/payload collisions return HTTP 409 `IDEMPOTENCY_KEY_REUSED`, and Redis failures return HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`. The execution TTL is 60 seconds; `REQUEST_IN_PROGRESS` and 503 responses include `Retry-After`. See `PROGRESSIVE_ENDPOINTS_FOR_SPRING.md` for the key structure and cache policy.
Progressive HTTP contract and infrastructure errors use the following typed JSON body and are declared for HTTP 400, 409, and 503 in the generated OpenAPI document. These errors are separate from normal HTTP 200 domain responses whose `status` is `ok`, `needs_clarification`, `invalid_request`, `not_found`, or `failed`.

`{"status":"error","error":{"code":"MACHINE_READABLE_CODE","message":"human-readable detail"}}`


The progressive V2 checkpoint, version/options validation, and stage-specific Idempotency-Key contract are always active. A missing header returns HTTP 400 `IDEMPOTENCY_KEY_REQUIRED`; every accepted progressive request uses Redis idempotency.
## 5. Status Handling

```text
ok
  Search completed and results may be shown.

needs_clarification
  Required metadata is missing. Spring/frontend should ask for missing_fields.

invalid_request
  Search option or request values are unsupported.

not_found
  Search executed but no usable candidate/result is available.

failed
  Unexpected internal or external dependency failure.
```

## 6. Query Source Values

```text
db_ohlcv
  Query feature was built from DB OHLCV candles.

db_ohlcv_with_image_tail
  DB coverage met the minimum threshold, but tail intervals were missing and patched from the submitted image.

image_extracted
  DB coverage was missing or insufficient, so the query feature was built from image-extracted chart shape.
```

Frontend-facing `input_pattern.extractionMethod` mapping:

```text
database
  Used stored DB OHLCV only. querySource = db_ohlcv

database_with_image_tail
  Used DB OHLCV as the primary source and patched the missing tail from the image. querySource = db_ohlcv_with_image_tail

image_fallback
  Used image recognition fallback because DB data was missing or coverage was insufficient. querySource = image_extracted
```

## 7. Warning Codes Spring Should Handle

```text
image_replacement_required
image_validation_failed
low_image_quality
missing_chart_metadata
metadata_extraction_failed
search_intent_interpretation_failed
low_metadata_confidence
low_search_intent_confidence
unsupported_search_intent
account_tier_restricted
unsupported_symbol
partial_date_range
invalid_search_option
market_data_lookup_failed
market_symbol_lookup_failed
db_ohlcv_not_found
db_ohlcv_partial_coverage
db_ohlcv_recent_lag
image_extracted_fallback
image_tail_patched
image_tail_patch_failed
image_candle_extraction_failed
feature_table_not_found
candidate_search_failed
ranking_failed
low_candidate_count
development_adapter
```

Important handling rules:

```text
needs_clarification + missing_fields
  Ask the user or Spring-side context to supply symbol, interval, or date_range.

failed + metadata_extraction_failed
  Metadata extraction failed and did not leave enough structured metadata to continue.
  If request/filename metadata is already sufficient, search may continue with the warning preserved.

failed + market_symbol_lookup_failed / market_data_lookup_failed
  A required market-symbol or source-candle repository read failed.

failed + candidate_search_failed / ranking_failed
  Candidate retrieval or expected ranking-data validation failed.

not_found + feature_table_not_found
  Feature tables are not available for the requested window size/version.

not_found + image_tail_patch_failed
  Do not retry as full image_extracted fallback automatically. The request path intentionally stops.

ok + db_ohlcv_partial_coverage + image_extracted_fallback
  DB coverage was poor, but image fallback produced candidates.

ok + db_ohlcv_recent_lag + image_tail_patched
  Recent DB lag was patched from the image and search completed.
```

## 8. Current Quality Work Not Yet Contract-Stable

The following areas are implemented at MVP level and must be improved before production quality is judged final.

Reranking:

```text
price_shape, candle_shape, wick, volume_pattern, and volatility currently use MVP formulas.
Next work should tune these formulas against real candidate quality and reduce obviously unrelated top_k matches.
```

OpenCV image extraction:

```text
Current extraction uses the OpenCV local fallback to detect the chart region, candle-color evidence, overlays, and fixed-window feature points. It is covered by multiple real-image and synthetic regressions rather than a single fixture. If no usable shape points are produced, the server returns `needs_clarification`, `missing_fields=["image"]`, and `image_candle_extraction_failed`. Low-quality points return the same clarification state with `low_image_quality`; they are not passed to candidate search. The server does not fabricate absolute OHLC candles from normalized pixels. Production hardening remains for additional exchange UI variants, user-specific color reversal, light/monochrome themes, and volume-area policy.
```

Real DB quality tests:

```text
After feature vectors are populated, test BTCUSDT 1h, GUAUSDT 1d, and other real queries.
Check top_k distance ordering, strange candidate frequency, market filters, and volume reranking behavior.
```


## Internal monitoring endpoint

Optional `GET /metrics` is outside the versioned search API. `MONITORING_ENABLED=true` and configured HTTP Basic
credentials are required; disabled returns 404 and missing/invalid credentials return 401. It returns Prometheus
text exposition, is not listed in OpenAPI, and does not change search payloads or existing health endpoints.
Operational access, web-process topology limits and scrape/log contracts are defined in [monitoring configuration](../monitoring/CONFIGURATION.md) and [main-server integration](../monitoring/MAIN_SERVER_INTEGRATION.md).

## Local chart image admission

Every supplied image is checked locally before metadata/intent resolution or market DB access in both `/searches` and `/searches/input-pattern`. Complete request fields or a chart-looking filename cannot bypass this check. JSON requests with no image retain their existing metadata-based flow. Progressive execution ownership is acquired before validation; completed rejection responses use the existing idempotency cache. No external AI call is made by the validator.

These are HTTP 200 domain responses, not multipart-format or infrastructure HTTP errors:

| Condition | status | warnings[].code | Client action |
| --- | --- | --- | --- |
| Insufficient local candle evidence, including uniform, non-chart or ambiguous images | needs_clarification | image_replacement_required | Show “차트정보를 인식할 수 없습니다. 다른 이미지를 첨부해 주세요.” |
| Image bytes cannot be decoded | needs_clarification | image_candle_extraction_failed | Request a readable replacement image |
| Local validation dependency/runtime failure | failed | image_validation_failed | Offer retry; do not label the user's image as invalid |
| Candlesticks confirmed, but subsequent image feature extraction fails/is low quality | needs_clarification | image_candle_extraction_failed / low_image_quality | Explain that chart features could not be read; request a clearer image |

Image replacement responses contain `missing_fields=["image"]`; validation runtime failures have no missing fields. Rejections have no input pattern, checkpoint or results and stop before OCR, intent resolution, DB lookup and ranking. A confirmed image may still use authoritative DB candles when metadata is sufficient; identity validation does not demand that image features be usable when they are not needed.

The local structural detector checks repeated bodies with centered wicks, or dense narrow two-color candle evidence in a detected plot. All images without sufficient candle evidence use the same replacement response; there is no separate “not a chart” versus “uncertain” classification. Color themes, compression, overlays and extremely narrow candles can also require a replacement. Synthetic tests and the local chart corpus do not establish production-wide accuracy. OpenCV is required for image admission; processing is bounded by a 2400-pixel longest edge and a candidate limit. Validation elapsed time is recorded under `image_validation`.

Spring should preserve `status`, `missing_fields` and warning codes for the frontend and stop the progressive flow on a non-`ok` input-pattern response. The frontend should branch on codes, not parse message text, and must not offer/issue `/results` without a successful checkpoint.

## Account-tier natural-language policy

All search request bodies accept top-level `account_tier: "FREE" | "PAID"`, including the multipart `request` JSON for `/searches` and `/searches/input-pattern`, JSON `/analysis/search`, and JSON `/searches/results`. Omission means `FREE`; explicit null, lowercase, and other values are rejected by request validation. Tier is supplied by trusted Spring orchestration, never inferred from prompt text, provider output, or search options.

`FREE` always uses local metadata/intent processing, even if OpenAI adapters are configured. A prompt outside basic local expression coverage returns one `account_tier_restricted` warning: “무료 계정에서는 복잡한 자연어 검색 조건을 이용할 수 없어 해당 조건은 검색에 반영되지 않았습니다.” This warning does not stop search: ordinary chart-shape results are returned when required inputs are present. Simple metadata hints remain available; mixed complex prompts do not override any requested filters or weights. Explicit `search_options` remain effective.

`PAID` permits configured external AI and advanced interpretation; it does not require a call or enable a disabled backend. With a local-only backend, uncovered conditions return `search_intent_interpretation_failed` with an inactive-feature message. Provider failure and low confidence use their respective warning codes. Successful advanced interpretation replaces the provisional local warning. Conditions that cannot be expressed by the execution schema still use `unsupported_search_intent`; paid access does not create arbitrary indicator/sequence filters. Qualitative thresholds and unsupported positional filters must not be guessed.

Local expression coverage is deterministic, not semantic understanding. Unregistered simple wording may produce a restriction warning; combinations of recognized words can also escape detection. Supported expressions include symbol, candle interval, a valid ISO date pair, existing market/exclusion/shape-emphasis hints, and ordinary search-request wording.

Integrated responses and `/input-pattern` return input warnings. Spring persists them alongside its checkpoint and retains them in final results and subsequent reads. `/results` has no original prompt and does not regenerate input warnings. Response DTOs, `search_context`, and the effective-options hash formula remain unchanged; account tier is not a search option.

## Progressive tier binding

Before executing or replaying either progressive stage, the dedicated search Redis atomically binds/checks `request_id` and the accepted tier. Only `/input-pattern` can initialize the binding. It is shared across processes and stages; a prompt or options change cannot upgrade it. Request payload hashes include the normalized top-level tier, so omission and explicit FREE are equivalent.

A mismatch returns HTTP 409 `ACCOUNT_TIER_MISMATCH` before provider/search work or cached-response reuse. An absent/expired binding at `/results` returns HTTP 409 `ACCOUNT_TIER_CONTEXT_MISSING`; corrupt records or Redis failure return HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`. A missing binding is not reconstructed from the result request. Start a new input-pattern logical request when the context is missing. Editing a prompt or changing an accepted tier also requires a new request ID.

The binding TTL is completed-response TTL plus in-progress TTL and is refreshed on a matching check. No user/account/billing state is stored here. The calculation checkpoint stays self-contained; authorization consistency additionally requires this Redis record. Execution version `account-policy-v1` isolates earlier response caches. Deploy search-server reception before Spring starts sending the field. Drain old in-flight searches at rollout; old checkpoints have no tier binding and require a fresh input-pattern request.
