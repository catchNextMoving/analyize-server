# Progressive Chart Search Endpoints for Spring

This document contains only the endpoint contract Spring should use to call the FastAPI Search Engine Server in progressive chart-search flows.

Spring remains the frontend-facing server. The Search Engine Server does not own SSE, polling, chat-message persistence, billing/token debit, or user authentication.

## Recommended Flow

```text
1. Spring -> Search Engine: POST /api/v1/searches/input-pattern
2. Search Engine -> Spring: returns input_pattern + search_context + effective_search_options
3. Spring: stores input_pattern, search_context, effective options and hash, then emits SSE
4. Spring -> Search Engine: POST /api/v1/searches/results
5. Search Engine -> Spring: returns result_set
6. Spring: keeps inputPattern, appends contentJson.resultSet, emits SSE
```

## 1. Input Pattern Analysis

```http
POST /api/v1/searches/input-pattern
Idempotency-Key: chart-search:{requestId}:input-pattern
Content-Type: multipart/form-data
```

Multipart parts:

```text
request: application/json, AnalysisSearchRequest JSON
image: image/jpeg or image/png
```

`request` uses the same shape as the existing `/api/v1/searches` `request` part. Spring should pass `chart_search_request.id` as `request_id`.

Request example:

```json
{
  "request_id": "123",
  "thread_id": "10",
  "user_message_id": "20",
  "image_ref": "30",
  "prompt_text": "Find similar chart windows.",
  "search_options": {
    "search_profile": "fixed_window",
    "distance_metric": "l2",
    "top_k": 20
  }
}
```

`window_size` is not an initial user or Spring input. The Search Engine derives it from the recognized/loaded chart candle count, returns it in `search_context.windowSize` and `effective_search_options.window_size`, and requires Spring to pass that effective value through unchanged to `/results`.

Response shape:

```json
{
  "status": "ok",
  "request_id": "123",
  "input_pattern": {
    "extractionConfidence": 1.0,
    "extractionMethod": "database"
  },
  "search_context": {
    "featureVersion": "chart-window-v1",
    "contextSchemaVersion": "chart-search-context-v1",
    "effectiveSearchOptionsHash": "sha256..."
  },
  "effective_search_options": {
    "search_profile": "fixed_window",
    "window_size": 48,
    "distance_metric": "l2",
    "top_k": 20
  },
  "effective_search_options_hash": "sha256...",
  "warnings": [],
  "missing_fields": []
}
```

Spring handling:

```text
chart_search_request.input_pattern_json = input_pattern
chart_search_request.search_context_json = search_context
chart_search_request.effective_search_options_json = effective_search_options
chart_search_request.effective_search_options_hash = effective_search_options_hash
chart_search_request.stage = INPUT_PATTERN_READY
assistant.contentJson.inputPattern = input_pattern
emit SSE chart-search
```

`input_pattern` is display data. `extractionMethod` is one of `database`, `database_with_image_tail`, or `image_fallback`, meaning stored DB candles, DB candles with an image-patched recent tail, or image-recognition fallback respectively. The frontend should use this field for its data provenance badge. `extractionConfidence` measures the resulting pattern rather than OCR metadata: pure DB is `1.0`, hybrid is weighted by DB candle count and image-tail quality, and image fallback uses image-shape quality. OCR confidence remains in `sourceChart.confidence`. DB display points use absolute OHLC wick extensions and fall back to the full OHLC range when the body-price span is flat; a hybrid applies that policy to the DB prefix and retains aligned image close levels in its tail. Full image fallback uses measured image-space display levels when available, otherwise close levels. Wick ratios alone never force points to global extrema; search vectors and checkpoint fields retain their existing four-channel contract. `search_context` is internal data for the later `/results` call. `assetClass`, `market`, `exchange`, and `instrumentType` are resolved from the `market_symbol` catalog when possible. For a symbol specified in the request, base-only values such as `BTC` are normalized from catalog candidates. Without an explicit hint, quote priority is `USDT > USDC > USD > FDUSD > BUSD > BTC > ETH`. External catalog rows may have nullable `exchange` or `market_type`; unresolved values remain nullable and do not receive a fabricated Binance identity. Binance fallback is limited to symbols that expose a recognized cryptocurrency market identity.

When only the image supplies the symbol and no venue is known, [exact source matching](../../market_data/POLICY.md#source-identity) applies. A unique listing can supply DB candles. An unresolved pair keeps `extractionMethod=image_fallback` and `querySource=image_extracted` when image extraction succeeds.

An external source chart, such as a stock that is absent from the cryptocurrency OHLCV database, still proceeds with `status=ok` and `querySource=image_extracted` when image-shape extraction succeeds. In that case `symbol`, `timeframe`, `rangeStart`, and `rangeEnd` are nullable. Missing values do not require clarification under `ANY_SYMBOL`/`ANY_TIMEFRAME`. The same structured source metadata is included in `input_pattern.sourceChart` and `search_context.sourceChart`.

```json
{
  "sourceChart": {
    "sourceType": "image",
    "assetClass": "equity",
    "instrumentName": "Onconic Therapeutics",
    "symbol": null,
    "exchange": "KRX",
    "interval": "1d",
    "dateRange": {
      "start_time": "2025-08-07T00:00:00+09:00",
      "end_time": "2026-08-06T00:00:00+09:00"
    },
    "instrumentType": "common_stock",
    "productForm": "cash",
    "chartType": "candlestick",
    "confidence": 0.9,
    "visibleTimeTicks": ["25/08/07", "10/01", "08/06"],
    "dateRangeIsInferred": true
  }
}
```

## 2. Similar Result Search

```http
POST /api/v1/searches/results
Idempotency-Key: chart-search:{requestId}:results
Content-Type: application/json
```

Request body:

```json
{
  "request_id": "123",
  "input_pattern": {},
  "search_context": {
    "featureVersion": "chart-window-v1",
    "contextSchemaVersion": "chart-search-context-v1",
    "effectiveSearchOptionsHash": "sha256..."
  },

  "search_options": {
    "search_profile": "fixed_window",
    "window_size": 48,
    "distance_metric": "l2",
    "top_k": 20
  }
}
```

Spring must pass through the `search_context` returned by `/input-pattern`. Spring persists and passes through `search_context`, `effective_search_options`, and `effective_search_options_hash` exactly as returned by `/input-pattern`; Spring does not recompute the hash. `/results` recomputes the canonical-JSON SHA-256 of the submitted options and compares it with `search_context.effectiveSearchOptionsHash`. A mismatch returns HTTP 409 `SEARCH_OPTIONS_MISMATCH`. Unsupported `featureVersion` and `contextSchemaVersion` values return HTTP 409 `FEATURE_VERSION_MISMATCH` and `CONTEXT_SCHEMA_VERSION_MISMATCH`; Spring marks the search FAILED. For `querySource=db_ohlcv`, `/results` reloads current DB candles, so an uncached retry may differ from its first execution. If that reload fails, `/results` returns `status=failed` with `market_data_lookup_failed` instead of reranking with an empty candle list. Expected ranking-data incompatibility returns `status=failed` with `ranking_failed`. Once the success response is recorded as COMPLETED in Redis, the same key reuses that response.

Response shape:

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
        "similarityScore": 0.81,
        "candidateListing": {
          "listingId": "binance-spot-btcusdt",
          "symbol": "BTCUSDT",
          "displayName": "BTCUSDT",
          "assetClass": "crypto",
          "exchange": "BINANCE",
          "marketType": "SPOT",
          "instrumentType": "spot_pair",
          "productForm": "cash",
          "dataProvider": "binance",
          "currency": null
        },
        "chartTarget": {
          "listingId": "binance-spot-btcusdt",
          "timeframe": "1d",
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

Spring handling:

```text
chart_search_request.stage = COMPLETED
chart_search_request.status = SUCCEEDED
store chart_search_result_set
keep assistant.contentJson.inputPattern
assistant.contentJson.resultSet = result_set
emit SSE chart-search
```

## 3. Zero Results

Zero results are not a Search Engine Server failure.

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

## 4. Needs Clarification

When required metadata is missing, the server returns `needs_clarification`.

```json
{
  "status": "needs_clarification",
  "request_id": "123",
  "input_pattern": null,
  "search_context": null,
  "warnings": [
    {
      "code": "missing_chart_metadata",
      "message": null
    }
  ],
  "missing_fields": ["symbol", "timeframe", "image"]
}
```

Spring may map this to the frontend `NEEDS_INPUT` state. Public `missing_fields` is limited to `symbol`, `timeframe`, `asset_class`, `instrument_type`, `product_form`, and `image`; `interval` and `date_range` are internal/legacy names and are not emitted. `message` is optional diagnostic context, so localization and control flow use only `status`, warning code, and `missing_fields`.

## Listing identity

Use `candidateListing.listingId`; `chartTarget.listingId` must match it. Source-chart identity must not replace candidate identity. Catalog rules: [market identity](../../market_data/POLICY.md).

## 6. Backward-Compatible Endpoint

The existing endpoint remains available.

```http
POST /api/v1/searches
Content-Type: multipart/form-data
```

This endpoint performs input-pattern analysis and final search in one request. Its response may include the existing `query`, `results` fields and the progressive compatibility fields `input_pattern`, `search_context`, and `result_set`.

For progressive UX, Spring should use `/input-pattern` and `/results`.

## Retry and HTTP errors

Use the same stage-specific key and payload for a technical retry. Completed responses are reused. HTTP 409 `REQUEST_IN_PROGRESS` includes `Retry-After`; a changed payload returns `IDEMPOTENCY_KEY_REUSED`. Missing/invalid keys return HTTP 400, and unavailable Redis returns HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`. Exact fields and codes: [API contract](API_CONTRACT.md).

## Result limit

For progressive calls, `search_options.top_k` is Spring's final `resultLimit` and its allowed values are 10, 20, and 30. The Search Engine Server derives its valid-candidate target as `top_k * 10`; incomplete candle windows do not count and later ranked feature rows backfill them. `/results` truncates final results to `top_k`.

[Fixture response-size observations](../../operations/RESPONSE_MEASUREMENTS.md)

## 9. Idempotency Header Contract

The progressive V2 checkpoint fields and HTTP 409 version/options contract are always active.

Both progressive endpoints always require the stage-specific `Idempotency-Key`. Missing or mismatched keys are rejected before OpenAI calls or major search work, and every accepted request uses Redis idempotency.

The existing integrated `/api/v1/searches` endpoint is outside this idempotency-header contract.

Input-stage `account_tier_restricted` warnings must be persisted by Spring alongside the checkpoint and retained in the final presentation. The warning alone allows `/results` to proceed; that endpoint has no original prompt and does not regenerate input warnings. A changed prompt requires a new logical request ID. See [backend-integration.md](SPRING_INTEGRATION.md).

### Accepted tier

Persist the accepted tier and send it unchanged in both stages/retries. A missing tier context requires a new input request; changed tiers are rejected before cached response reuse. See [tier error contract](API_CONTRACT.md).

[Korean counterpart](../../../../ko/search-engine/application/integration/PROGRESSIVE_ENDPOINTS_ko.md)
