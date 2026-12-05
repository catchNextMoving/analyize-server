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

`request` may be a normal UTF-8 form field or an `application/json` file part and must pass `AnalysisSearchRequest` validation. Missing, duplicate, unknown, malformed, oversized, or wrongly typed parts return structured `400`/`413`/`415` details such as `missing_request_part`, `duplicate_image_part`, `unknown_multipart_part`, `malformed_multipart`, or `unsupported_media_type`.

Progressive chart search integrations should prefer the staged endpoints below.

```text
POST /api/v1/searches/input-pattern
Content-Type: multipart/form-data

parts:
- request: application/json part, AnalysisSearchRequest JSON
- image: optional chart image file, image/jpeg or image/png
```

This endpoint creates display-oriented `input_pattern`, search-resume `search_context`, and the applied `effective_search_options` plus hash from the submitted image and request. Spring stores `input_pattern` as `contentJson.inputPattern` on the ASSISTANT message and uses it for SSE/polling snapshots. `search_context` is not display data; it is an internal payload to persist and send back to `/searches/results`.

Spring sends top-level `search_pipeline_version: "v1" | "v2"`; omission means `v1`. `/input-pattern` preserves it as `search_context.searchPipelineVersion`.

```text
POST /api/v1/searches/results
Content-Type: application/json

body:
- SearchResultsRequest
```

This endpoint receives top-level `search_pipeline_version`, `input_pattern`, `search_context`, and `search_options`, then returns the final `result_set`. The top-level version must match `search_context.searchPipelineVersion`; mismatch returns HTTP 409 `SEARCH_PIPELINE_VERSION_MISMATCH`. Spring appends the result to the same ASSISTANT message as `contentJson.resultSet`.

For V2, Spring must route traffic only after the backend-owned V52 sidecar units and HNSW indexes are active. Candidate retrieval filters `feature_version`, `interval_code`, and applicable replicated metadata directly on the price sidecar. Inside the same bounded candidate stage it joins the original fixed feature row and catalog, applying volume and asset/instrument/product filters before the ANN lane limit. The sidecar therefore does not duplicate volume summaries. Missing or incompatible V2 sidecar artifacts produce a failed result with `CANDIDATE_SEARCH_FAILED`; the Search Engine Server never changes that request to V1 automatically.

V2 derives input-window exclusion internally from the persisted source identity and known date range; it is not a caller-supplied effective option. Overlap is excluded across spot/futures before candidate limits and after start refinement. Final results retain the highest similarity for overlapping spot/futures siblings of the same pair and interval. Existing persisted result sets are not rewritten; a fresh logical search is required to obtain changed results.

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
  "search_pipeline_version": "v1",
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
search_pipeline_version  v1 or v2; omission means v1 and routing is request-scoped
search_profile   required for search; MVP supports fixed_window only
distance_metric  MVP supports l2 only; cosine returns invalid_request
window_size      rejected in initial AnalysisSearchRequest payloads (/analysis/search, /searches, /input-pattern); derived from the chart and returned in query, search_context, and effective_search_options
top_k            final result count, one of 10, 20, or 30; the valid stage-1 candidate target is top_k * 10 (100, 200, or 300)
symbol           optional if metadata extraction can find it from image
interval         optional if metadata extraction can find it from image; supported values are 5m, 15m, 30m, 1h, 4h, 1d, 3d, 1w
date_range       optional if metadata extraction can infer it from image ticks
```

Unknown fields are rejected at every request nesting level. JSON endpoints use FastAPI validation and return HTTP 422; multipart endpoints wrap an invalid `request` part as HTTP 400 `invalid_request_json`. Datetimes must include a timezone offset, are normalized to UTC internally, and an end time must be later than its start time. Numeric search values must be finite; rerank weights must be non-negative with at least one positive weight.

Multipart validation details include the error type, field location, and message, while omitting raw input and internal exception context. Date-range and weight validation failures use the same serializable HTTP 400 response.

V1 rerank defaults are `price_shape=0.30`, `candle_shape=0.30`, `wick=0.20`, `volume_pattern=0.15`, and `volatility=0.05`. V2 defaults are `0.82`, `0.07`, `0.07`, `0.02`, and `0.02`. Explicitly supplied fields, including zero, are preserved.

Intervals `5m`, `15m`, and `30m` support only Binance `BTCUSDT` and `ETHUSDT` for `SPOT` and `USD_M_FUTURES`.

## 3. Search Filters

Currently supported filters:

```text
market_types            candidate markets (e.g. USD_M_FUTURES, SPOT), in any order. A classified crypto sourceChart selects its own source market.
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

Source identity fields preserve resolved catalog values and may remain null for external instruments. See [market identity policy](../../market_data/POLICY.md).

If metadata required for a selected restriction cannot be identified, the server must not silently widen to an unrestricted search. It returns `needs_clarification` with `missing_fields`. For example, `SAME_SYMBOL_ONLY` without a symbol asks for `symbol`, `SAME_INSTRUMENT_TYPE` without an exact type asks for `instrument_type`, and `SAME_PRODUCT_FORM` without cash/derivative classification asks for `product_form`.

Public `missing_fields` is a closed, language-neutral set: `symbol`, `timeframe`, `asset_class`, `instrument_type`, `product_form`, and `image`. Both integrated and progressive responses use `timeframe`; the legacy integrated value `interval` is no longer emitted. The metadata extractor may still track `interval` and `date_range` internally. When a request has neither a date range nor an image from which a query pattern can be reconstructed, the public clarification field is `image`, not the internal `date_range` name.

Spring and frontend should treat these names and meanings as stable for MVP integration. `warnings[].message` is optional diagnostic context and is not a localization or branching contract. Clients must decide from `status`, `warnings[].code`, and `missing_fields` only.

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
    "searchPipelineVersion": "v2",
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

V2 image-only checkpoints can include `imagePriceChannels`, ordered open, high, low and close. All four arrays have equal length and share a normalized vertical axis from 0 to 1. Their length can differ from `windowSize`. A complete native trace uses `chart-search-image-turn-v1`. A lattice measured through gaps can carry `imagePriceMask` with `chart-search-observed-slots-v1`. Each `true` corresponds to the next OHLC observation, and each `false` occupies time without adding a value. The mask has 16–512 positions, measured endpoints, at least 16 observations and 85% coverage, with observations in each of eight equal-duration bins. A checkpoint without measured prices uses `chart-search-context-v1`. Spring persists and forwards the full JSON. During a mixed-version deployment, route checkpoints to readers that support their schema.

The `featureVector` array is abbreviated in this example. Its actual length is exactly `windowSize * 4` (192 values for window size 48), and response/request validation enforces that dimension.

`input_pattern.points` is display data, distinct from the full search feature. Projection policy: [query preparation](../../query_preparation/POLICY.md).

`search_context` is required for `/searches/results`; the server uses its complete `featureVector`, including body and wick channels. Spring passes the `/input-pattern` `effective_search_options` back as `search_options` unchanged and repeats the same top-level `search_pipeline_version`. The pipeline-version mismatch, canonical options-hash mismatch, and unsupported feature/context versions return HTTP 409 `SEARCH_PIPELINE_VERSION_MISMATCH`, `SEARCH_OPTIONS_MISMATCH`, `FEATURE_VERSION_MISMATCH`, or `CONTEXT_SCHEMA_VERSION_MISMATCH` respectively.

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

The two stages require `chart-search:{requestId}:input-pattern` and `chart-search:{requestId}:results` Idempotency-Key values. Redis atomically claims `IN_PROGRESS` before work and keeps completed HTTP 200 JSON for one hour. Concurrent duplicates return HTTP 409 `REQUEST_IN_PROGRESS`, key/payload collisions return HTTP 409 `IDEMPOTENCY_KEY_REUSED`, and Redis failures return HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`. The execution TTL is 60 seconds; `REQUEST_IN_PROGRESS` and 503 responses include `Retry-After`. See [progressive call examples](PROGRESSIVE_ENDPOINTS.md) for caller behavior and [idempotency implementation](../code/IDEMPOTENCY.md) for storage mechanics.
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
  Branch on missing_chart_metadata and ask for the listed standard fields.
  Never parse warnings[].message or expect interval/date_range in missing_fields.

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

## Local chart image admission

Every supplied image is checked locally before metadata/intent resolution or market DB access in both `/searches` and `/searches/input-pattern`. Complete request fields or a chart-looking filename cannot bypass this check. JSON requests with no image retain their existing metadata-based flow. Progressive execution ownership is acquired before validation; completed rejection responses use the existing idempotency cache. No external AI call is made by the validator.

These are HTTP 200 domain responses, not multipart-format or infrastructure HTTP errors:

| Condition | status | warnings[].code | Client action |
| --- | --- | --- | --- |
| Insufficient local candle evidence, including uniform, non-chart or ambiguous images | needs_clarification | image_replacement_required | Localize a replacement-image request from the code |
| Image bytes cannot be decoded | needs_clarification | image_candle_extraction_failed | Request a readable replacement image |
| Local validation dependency/runtime failure | failed | image_validation_failed | Offer retry; do not label the user's image as invalid |
| Candlesticks confirmed, but subsequent image feature extraction fails/is low quality | needs_clarification | image_candle_extraction_failed / low_image_quality | Explain that chart features could not be read; request a clearer image |

Image replacement responses contain `missing_fields=["image"]`; validation runtime failures have no missing fields. Rejections have no input pattern, checkpoint or results and stop before OCR, intent resolution, DB lookup and ranking. A confirmed image may still use authoritative DB candles when metadata is sufficient; identity validation does not demand that image features be usable when they are not needed.

Detector evidence and limits are defined in [image admission policy](../../chart_interpretation/POLICY.md).

Spring should preserve `status`, `missing_fields` and warning codes for the frontend and stop the progressive flow on a non-`ok` input-pattern response. The frontend should branch on codes, localize its own user-facing copy, ignore optional diagnostic message text for control flow, and must not offer/issue `/results` without a successful checkpoint.

## Account-tier natural-language policy

All search request bodies accept top-level `account_tier: "FREE" | "PAID"`, including the multipart `request` JSON for `/searches` and `/searches/input-pattern`, JSON `/analysis/search`, and JSON `/searches/results`. Omission means `FREE`; explicit null, lowercase, and other values are rejected by request validation. Tier is supplied by trusted Spring orchestration, never inferred from prompt text, provider output, or search options.

FREE uses local processing; PAID permits configured providers. Unapplied conditions produce warnings rather than silently changing explicit options. Supported expressions and warning precedence: [intent policy](../../search_intent/POLICY.md).

Integrated responses and `/input-pattern` return input warnings. Spring persists them alongside its checkpoint and retains them in final results and subsequent reads. `/results` has no original prompt and does not regenerate input warnings. Response DTOs, `search_context`, and the effective-options hash formula remain unchanged; account tier is not a search option.

## Progressive tier errors

HTTP 409 `ACCOUNT_TIER_MISMATCH` rejects changed tiers; HTTP 409 `ACCOUNT_TIER_CONTEXT_MISSING` requires a fresh input-pattern request. Redis failure/corruption returns HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`. See [checkpoint and retry policy](../POLICY.md).

## Request-scoped search engines

`search_pipeline_version` is a compatibility wire name whose value is an extensible lowercase engine id. The service preserves the id through `search_context.searchPipelineVersion` and requires the same id at the results stage. V1 and V2 are explicitly registered. Spring selects V2 only after its required backend artifacts are active; adding another runtime requires a separate explicit registration.

A syntactically valid but unregistered engine id returns HTTP 200 with domain status `invalid_request` and an `invalid_search_option` warning, before provider calls or candidate retrieval. It never falls back to another engine. Progressive key, account-tier and checkpoint conflicts retain their existing HTTP error precedence.

[Korean counterpart](../../../../ko/search-engine/application/integration/API_CONTRACT_ko.md)

### Candidate failure diagnostics and pending contract

The current wire response keeps `warnings[].code=candidate_search_failed` and the existing `code/message` warning shape. Repository timeout, unavailability, and invalid responses are not distinguishable from that code. Search execution preserves the typed repository failure internally and in structured diagnostics (`failure_reason=repository_timeout|repository_unavailable|repository_invalid_response`). No raw exception, SQL or credentials are sent to clients. A repository timeout can mean statement cancellation, pool acquisition timeout or an exhausted deadline, not necessarily a network outage.

A proposed future optional `warnings[].reason` would expose those bounded reason values. It is **not emitted by this implementation**: the current Spring warning DTO declares only code/message with strict unknown-field handling. Coordinate DTO acceptance, persistence/retrieval and public error mapping before adding the response field. Preserve the generic fallback for reason-absent and previously cached responses. See the separate Spring handoff; never parse diagnostic message text.
