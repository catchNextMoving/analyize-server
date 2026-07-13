# Progressive Chart Search Endpoints for Spring

This document contains only the endpoint contract Spring should use to call the FastAPI Search Engine Server in progressive chart-search flows.

Spring remains the frontend-facing server. The Search Engine Server does not own SSE, polling, chat-message persistence, billing/token debit, or user authentication.

## Recommended Flow

```text
1. Spring -> Search Engine: POST /api/v1/searches/input-pattern
2. Search Engine -> Spring: returns input_pattern + search_context
3. Spring: stores input_pattern, updates ASSISTANT contentJson.inputPattern, emits SSE
4. Spring -> Search Engine: POST /api/v1/searches/results
5. Search Engine -> Spring: returns result_set
6. Spring: keeps inputPattern, appends contentJson.resultSet, emits SSE
```

## 1. Input Pattern Analysis

```http
POST /api/v1/searches/input-pattern
Content-Type: multipart/form-data
```

Multipart parts:

```text
request: application/json, AnalysisSearchRequest JSON
image: image/jpeg or image/png
```

`request` uses the same shape as the existing `/api/v1/searches` `request` part. Spring should pass `chart_search_request.id` as `request_id`.

Response shape:

```json
{
  "status": "ok",
  "request_id": "123",
  "input_pattern": {
    "extractionMethod": "database"
  },
  "search_context": {},
  "warnings": [],
  "missing_fields": []
}
```

Spring handling:

```text
chart_search_request.input_pattern_json = input_pattern
chart_search_request.search_context_json = search_context
chart_search_request.stage = INPUT_PATTERN_READY
assistant.contentJson.inputPattern = input_pattern
emit SSE chart-search
```

`input_pattern` is display data. `extractionMethod` is one of `database`, `database_with_image_tail`, or `image_fallback`, meaning stored DB candles, DB candles with an image-patched recent tail, or image-recognition fallback respectively. The frontend should use this field for its data provenance badge. `search_context` is internal data for the later `/results` call. `assetClass`, `market`, `exchange`, and `instrumentType` are resolved from the `market_symbol` catalog when possible. Base-only symbols such as `BTC` are normalized from catalog candidates. Without an explicit hint, quote priority is `USDT > USDC > USD > FDUSD > BUSD > BTC > ETH`.

## 2. Similar Result Search

```http
POST /api/v1/searches/results
Content-Type: application/json
```

Request body:

```json
{
  "request_id": "123",
  "input_pattern": {},
  "search_context": {},
  "search_options": {
    "search_profile": "fixed_window",
    "window_size": 48,
    "distance_metric": "l2",
    "top_k": 20
  }
}
```

Spring must pass through the `search_context` returned by `/input-pattern`. `search_context` is required. The Search Engine Server uses `search_context.featureVector` and does not reconstruct search features from `input_pattern.points`. `request_id`, `searchProfile`, `distanceMetric`, and `windowSize` must match between `search_context` and the request `search_options`. When `querySource` is `db_ohlcv`, `rangeStart` and `rangeEnd` let `/results` reload query candles for reranking.

Response shape:

```json
{
  "status": "ok",
  "request_id": "123",
  "result_set": {
    "status": "succeeded",
    "resultCount": 20,
    "chartPreviewLimit": 4,
    "results": []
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

`listingId` uses the Spring market catalog format.

```text
USD_M_FUTURES  -> binance-perp-btcusdt
SPOT           -> binance-spot-btcusdt
COIN_M_FUTURES -> binance-coinm-perp-btcusd
```

The current default Binance futures result is returned as `binance-perp-btcusdt`.

## 6. Backward-Compatible Endpoint

The existing endpoint remains available.

```http
POST /api/v1/searches
Content-Type: multipart/form-data
```

This endpoint performs input-pattern analysis and final search in one request. Its response may include the existing `query`, `results` fields and the progressive compatibility fields `input_pattern`, `search_context`, and `result_set`.

For progressive UX, Spring should use `/input-pattern` and `/results`.
