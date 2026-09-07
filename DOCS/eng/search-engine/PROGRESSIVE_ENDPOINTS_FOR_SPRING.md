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

`input_pattern` is display data. `extractionMethod` is one of `database`, `database_with_image_tail`, or `image_fallback`, meaning stored DB candles, DB candles with an image-patched recent tail, or image-recognition fallback respectively. The frontend should use this field for its data provenance badge. `extractionConfidence` measures the resulting pattern rather than OCR metadata: pure DB is `1.0`, hybrid is weighted by DB candle count and image-tail quality, and image fallback uses image-shape quality. OCR confidence remains in `sourceChart.confidence`. DB display points use absolute OHLC wick extensions and fall back to the full OHLC range when the body-price span is flat; a hybrid applies that policy to the DB prefix and permits ratio-based wick promotion only in its image tail. `search_context` is internal data for the later `/results` call. `assetClass`, `market`, `exchange`, and `instrumentType` are resolved from the `market_symbol` catalog when possible. Base-only symbols such as `BTC` are normalized from catalog candidates. Without an explicit hint, quote priority is `USDT > USDC > USD > FDUSD > BUSD > BTC > ETH`. External catalog rows may have nullable `exchange` or `market_type`; unresolved values remain nullable and do not receive a fabricated Binance identity. Binance fallback is limited to symbols that expose a recognized cryptocurrency market identity.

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
      "message": "required chart metadata is missing"
    }
  ],
  "missing_fields": ["symbol", "interval", "date_range"]
}
```

Spring may map this to the frontend `NEEDS_INPUT` state.

## 5. Listing ID

Each result is identified by `candidateListing`. Search and ranking preserve this object from the matched candidate; they never copy identity fields from `sourceChart` and never invent a Binance default in response assembly. `chartTarget.listingId` must equal `candidateListing.listingId`.

The current Binance catalog uses these listing IDs:

```text
USD_M_FUTURES  -> binance-perp-btcusdt
SPOT           -> binance-spot-btcusdt
COIN_M_FUTURES -> binance-coinm-perp-btcusd
```

Future equity, ETF, commodity, and other corpora must provide their own stable listing IDs through the candidate catalog.

## 6. Backward-Compatible Endpoint

The existing endpoint remains available.

```http
POST /api/v1/searches
Content-Type: multipart/form-data
```

This endpoint performs input-pattern analysis and final search in one request. Its response may include the existing `query`, `results` fields and the progressive compatibility fields `input_pattern`, `search_context`, and `result_set`.

For progressive UX, Spring should use `/input-pattern` and `/results`.

## 7. Idempotency and Error Contract

Both progressive endpoints use `Idempotency-Key` for technical retries of the same `request_id`. The physical Redis key consists of the configured key prefix, stage, current feature/context versions, the search-execution version (`account-policy-v1`), and the SHA-256 of `Idempotency-Key`. The execution version changes when completed responses from an older analysis pipeline must not be reused. The canonical payload hash and `/input-pattern` image-bytes hash are stored in the Redis value. The payload hash is intentionally not part of the physical key so a different payload under the same key can be reported as `IDEMPOTENCY_KEY_REUSED`.

- The first request atomically claims `IN_PROGRESS` through a Lua script before OpenAI or search work starts.
- A concurrent request with the same key and payload receives HTTP 409 `REQUEST_IN_PROGRESS` and `Retry-After: 5`.
- A completed request returns the stored HTTP 200 JSON response without re-execution.
- A different payload under the same key receives HTTP 409 `IDEMPOTENCY_KEY_REUSED`.
- Redis read/write failure prevents work and success delivery, returning HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE` with `Retry-After`.
- Only `ok`, `not_found`, `needs_clarification`, and deterministic `invalid_request` responses become COMPLETED. Internal 5xx, OpenAI/DB timeout, and `failed` responses are not completed-cache entries.

Error bodies use `{"status":"error","error":{"code":"...","message":"..."}}`. A missing header always returns HTTP 400 `IDEMPOTENCY_KEY_REQUIRED`; a requestId/stage mismatch returns HTTP 400 `INVALID_IDEMPOTENCY_KEY`.

`IN_PROGRESS` has a 60-second TTL, `COMPLETED` has a one-hour TTL, and there is no heartbeat. Completion and release require a matching execution token. The official [OpenAI Responses create contract](https://developers.openai.com/api/reference/cli/resources/responses/methods/create) does not expose a provider idempotency key, so Redis cannot guarantee exactly-once across the narrow crash window after the provider accepted a request but before the COMPLETED record was written.

## 8. Result Count and Measured Response Sizes

For progressive calls, `search_options.top_k` is Spring's final `resultLimit` and its allowed values are 10, 20, and 30. The Search Engine Server derives its valid-candidate target as `top_k * 10`; incomplete candle windows do not count and later ranked feature rows backfill them. `/results` truncates final results to `top_k`.

Compact UTF-8 JSON measured on the in-memory fixture on 2026-08-23:

| Response | Serialized size | Actual results |
|---|---:|---:|
| `/input-pattern` average/max | 7,270 / 7,270 bytes | - |
| `/results`, limit 10 | 5,695 bytes | 10 |
| `/results`, limit 20 | 11,123 bytes | 20 |
| `/results`, limit 30 | 13,293 bytes | 24 |

These are fixture measurements, not universal production maxima. No arbitrary response-size cap is set yet; operational measurements should precede that decision.

## 9. Idempotency Header Contract

The progressive V2 checkpoint fields and HTTP 409 version/options contract are always active.

Both progressive endpoints always require the stage-specific `Idempotency-Key`. Missing or mismatched keys are rejected before OpenAI calls or major search work, and every accepted request uses Redis idempotency.

The existing integrated `/api/v1/searches` endpoint is outside this idempotency-header contract.

Input-stage `account_tier_restricted` warnings must be persisted by Spring alongside the checkpoint and retained in the final presentation. The warning alone allows `/results` to proceed; that endpoint has no original prompt and does not regenerate input warnings. A changed prompt requires a new logical request ID. See `backend-integration.md`.

### Progressive tier binding

Before executing or replaying either progressive stage, the dedicated search Redis atomically binds/checks `request_id` and the accepted tier. Only `/input-pattern` can initialize the binding. It is shared across processes and stages; a prompt or options change cannot upgrade it. Request payload hashes include the normalized top-level tier, so omission and explicit FREE are equivalent.

A mismatch returns HTTP 409 `ACCOUNT_TIER_MISMATCH` before provider/search work or cached-response reuse. An absent/expired binding at `/results` returns HTTP 409 `ACCOUNT_TIER_CONTEXT_MISSING`; corrupt records or Redis failure return HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`. A missing binding is not reconstructed from the result request. Start a new input-pattern logical request when the context is missing. Editing a prompt or changing an accepted tier also requires a new request ID.

The binding TTL is completed-response TTL plus in-progress TTL and is refreshed on a matching check. No user/account/billing state is stored here. The calculation checkpoint stays self-contained; authorization consistency additionally requires this Redis record. Execution version `account-policy-v1` isolates earlier response caches. Deploy search-server reception before Spring starts sending the field. Drain old in-flight searches at rollout; old checkpoints have no tier binding and require a fresh input-pattern request.
