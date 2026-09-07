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
- request: application/json part, AnalysisSearchRequest JSON
- image: optional image/jpeg or image/png file
```

The HTTP input adapter uses Starlette's standard streaming multipart parser. A bounded request stream enforces the configured image limit plus 1 MiB overhead even when `Content-Length` is absent. File parts are spooled by the parser and read in bounded chunks. The server never performs raw boundary splitting or legacy part-name recovery. api/multipart_search.py owns multipart parsing and image-input validation; api/analysis.py retains only endpoint orchestration.

Only one `request` and at most one `image` part are accepted; unknown or duplicate parts are rejected. `request` must be UTF-8 JSON and pass `AnalysisSearchRequest` validation. `image` magic must identify PNG or JPEG, an explicit MIME must agree with that signature, and byte/pixel/side limits are checked before OCR or image feature work.

Search execution logic does not use natural language directly. Natural language first goes through search-intent interpretation and is normalized into `SearchOption`, metadata supplements, filters, and reranking weights. Search then runs from those structured settings.

The FastAPI application constructs one `AnalysisService` object graph from validated startup settings and stores it on application state. Integrated and progressive routes reuse that instance, including repository/provider objects and their internal caches, instead of rebuilding it per request. Invalid backend/provider configuration therefore fails during application creation.

After each flow prepares its query feature, query-candle source, and effective options, both use the same `SearchExecutionService` for candidate lookup, feature-table/repository failure conversion, empty-candidate handling, lazy query-candle loading, reranking, and final `top_k` truncation. The common result uses `not_found` internally. The integrated response preserves top-level `not_found`, while the progressive response preserves its established top-level `ok` with `result_set.status=not_found` representation.

`AnalysisService` coordinates this flow through four focused components: `SearchRequestResolver` for metadata/intent/catalog interpretation, `QueryPreparationService` for DB/image source selection and fallback, `SearchExecutionService` for candidate search and reranking, and `SearchResponseMapper` for external response construction. ProgressiveContractValidator returns typed invariant violations for both the HTTP boundary and domain service; the API converts version/hash violations to HTTP 409 while the service maps domain violations to structured search responses. Integrated and progressive options use the same `search_options` policy builder. Quote and market-type ordering is defined once in `domain/market_policy.py`.

Before metadata extraction, SearchRequestResolver runs LocalChartImageValidator on every supplied image. It admits locally supported candlestick structures and otherwise requests a replacement through needs_clarification + image_replacement_required, without separating non-chart and uncertain images. Decode failures retain their existing image extraction failure response. Runtime failures return failed. This pixel-only gate cannot be bypassed by supplied metadata or DB coverage and never calls an external provider. Image-less requests retain their existing flow. Image feature quality remains a separate check after admission; see the local image admission contract in API_CONTRACT.md.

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

The metadata extractor is selected with `METADATA_EXTRACTOR_BACKEND`. The safe default is `local_ocr`.

```text
local_ocr
  - trusts request fields and filename/prompt hints first
  - decodes images and writes debug crops with OpenCV
  - reads symbol, interval, and x-axis tick text with RapidOCR ONNX runtime
  - estimates date_range with a rule parser

hybrid
  - calls OpenAI vision only when local_ocr still has missing fields
  - safely falls back to local_ocr when OPENAI_API_KEY is absent
  - enable only after product policy and user consent allow external image transfer

openai
  - uses local_ocr as the fallback and fills missing source metadata with OpenAI vision
  - requires OPENAI_API_KEY
```

The OpenAI vision prompt supports stock, ETF, index, commodity, forex, and cryptocurrency source charts and does not convert a source instrument name into a cryptocurrency symbol.

Local OCR principles:

```text
Trust structured request/UI values and prompt/filename hints first.
Use local OCR only for missing image-derived fields.
When metadata remains incomplete but image-shape extraction is usable, continue with image_extracted search.
```

Server implementation:

```text
ChartMetadataExtractor
  - fallback extractor used by LocalChartMetadataExtractor
  - request field > filename/prompt hint precedence

OpenAIChartMetadataExtractor
  - fills source instrument name, asset class, interval, and date range in hybrid/openai modes

LocalChartMetadataExtractor
  - local-first stage used by every metadata backend
  - fills metadata with request field > filename/prompt hint > OCR result precedence
  - estimates the visible date range by linearly interpolating x-axis tick positions
```

The server returns `needs_clarification` only when no image is usable or the selected search scope truly requires missing metadata.

```text
missing_fields:
- symbol
- interval
- date_range
```

## 3. Natural Language Search Intent Resolution

After chart metadata extraction, and before missing-field handling or DB lookup, the server interprets natural-language search intent.

Inputs:

```text
prompt_text
UI/search settings
Spring API context
chart metadata extraction result
```

Outputs:

```text
metadata_overrides
  symbol
  interval
  date_range

filters
  market_types
  timeframe_mode
  symbol_mode
  asset_scope
  instrument_type_scope
  product_form_scope
  exclude_symbols
  start_time_from
  end_time_to
  min_avg_quote_volume
  min_max_quote_volume
  min_total_quote_volume
  min_volume_spike_ratio

rerank_weights
  price_shape
  candle_shape
  wick
  volume_pattern
  volatility

unsupported_conditions
confidence
```

Server implementation:

```text
HeuristicSearchIntentResolver
  - default
  - not a general natural-language understanding layer
  - only extracts explicit symbol/interval/market/exclude/weight hints

OpenAISearchIntentResolver
  - used when SEARCH_INTENT_RESOLVER_BACKEND=openai
  - sends prompt_text and current metadata/search_options to OpenAI Responses API
  - validates strict JSON schema output and merges only allowed SearchOption values
```

Merge precedence:

```text
explicit request/UI values
-> natural-language intent result
-> server defaults
```

OpenAI output is never used directly as a search execution plan. Only values that pass the server's schema, enum, and range validation are merged into `AnalysisSearchRequest.search_options` and metadata.

When confidence is low, the server does not apply the interpreted values and returns a `low_search_intent_confidence` warning. Unsupported conditions are returned as `unsupported_search_intent` warnings. If the OpenAI call fails, the server keeps the heuristic result and adds `search_intent_interpretation_failed`.

### Account-tier natural-language policy

All search request bodies accept top-level `account_tier: "FREE" | "PAID"`, including the multipart `request` JSON for `/searches` and `/searches/input-pattern`, JSON `/analysis/search`, and JSON `/searches/results`. Omission means `FREE`; explicit null, lowercase, and other values are rejected by request validation. Tier is supplied by trusted Spring orchestration, never inferred from prompt text, provider output, or search options.

`FREE` always uses local metadata/intent processing, even if OpenAI adapters are configured. A prompt outside basic local expression coverage returns one `account_tier_restricted` warning: “무료 계정에서는 복잡한 자연어 검색 조건을 이용할 수 없어 해당 조건은 검색에 반영되지 않았습니다.” This warning does not stop search: ordinary chart-shape results are returned when required inputs are present. Simple metadata hints remain available; mixed complex prompts do not override any requested filters or weights. Explicit `search_options` remain effective.

`PAID` permits configured external AI and advanced interpretation; it does not require a call or enable a disabled backend. With a local-only backend, uncovered conditions return `search_intent_interpretation_failed` with an inactive-feature message. Provider failure and low confidence use their respective warning codes. Successful advanced interpretation replaces the provisional local warning. Conditions that cannot be expressed by the execution schema still use `unsupported_search_intent`; paid access does not create arbitrary indicator/sequence filters. Qualitative thresholds and unsupported positional filters must not be guessed.

Local expression coverage is deterministic, not semantic understanding. Unregistered simple wording may produce a restriction warning; combinations of recognized words can also escape detection. Supported expressions include symbol, candle interval, a valid ISO date pair, existing market/exclusion/shape-emphasis hints, and ordinary search-request wording.

Integrated responses and `/input-pattern` return input warnings. Spring persists them alongside its checkpoint and retains them in final results and subsequent reads. `/results` has no original prompt and does not regenerate input warnings. Response DTOs, `search_context`, and the effective-options hash formula remain unchanged; account tier is not a search option.

### Progressive tier binding

Before executing or replaying either progressive stage, the dedicated search Redis atomically binds/checks `request_id` and the accepted tier. Only `/input-pattern` can initialize the binding. It is shared across processes and stages; a prompt or options change cannot upgrade it. Request payload hashes include the normalized top-level tier, so omission and explicit FREE are equivalent.

A mismatch returns HTTP 409 `ACCOUNT_TIER_MISMATCH` before provider/search work or cached-response reuse. An absent/expired binding at `/results` returns HTTP 409 `ACCOUNT_TIER_CONTEXT_MISSING`; corrupt records or Redis failure return HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`. A missing binding is not reconstructed from the result request. Start a new input-pattern logical request when the context is missing. Editing a prompt or changing an accepted tier also requires a new request ID.

The binding TTL is completed-response TTL plus in-progress TTL and is refreshed on a matching check. No user/account/billing state is stored here. The calculation checkpoint stays self-contained; authorization consistency additionally requires this Redis record. Execution version `account-policy-v1` isolates earlier response caches. Deploy search-server reception before Spring starts sending the field. Drain old in-flight searches at rollout; old checkpoints have no tier binding and require a fresh input-pattern request.

## 4. Query Source Resolution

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

## 5. Image Fallback Shape Extraction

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

- chart_region_method
- chart_region_confidence
- chart_region_fallback_used
```text
ImageExtractionQuality
- chart_region_detected
- candle_count_estimate
- body_detection_ratio
- wick_detection_ratio
- quality_score
```

If shape points cannot be produced, full image fallback stops before candidate search and returns `needs_clarification`, `missing_fields=["image"]`, and `image_candle_extraction_failed` with `이미지로부터 차트 특징을 추출하지 못했습니다. 이미지를 다시 첨부해 주세요.` A fully populated target vector can still be low quality when direct detection coverage is poor and interpolation supplied most points. A shape `quality_score` below `0.35` is never used for a full search or a recent-tail patch. This low-quality case returns the same clarification state with `low_image_quality` and `이미지 품질이 저조합니다. 다른 이미지를 선택해 주세요.` A low-quality tail patch is skipped and the usable DB source remains unchanged.

`ChartRegionDetector` resolves the price-panel boundary before candle extraction. On portrait mobile screenshots it first uses repeated long vertical grid lines; colored foreground is the second initial detection method, and `layout_fallback` supplies an initial candidate only when both fail. Within that candidate, cleaned candle-color row activity is checked for a sustained inactive gap with price evidence above and volume evidence below. When found, the boundary is trimmed at the gap and reported as `price_volume_split`; otherwise the initial boundary is retained. `chart_region_detected` is true only for evidence-backed detection, while `chart_region_fallback_used` records an unrefined layout estimate separately. A fallback can still be usable when direct candle evidence passes the same quality threshold. Separating the volume panel at this stage prevents volume bars from becoming false low-price candles.

`ImageShapeExtractor` splits candle color masks inside the detected price panel into target-window bins and creates normalized structure points. It removes the indicator legend band, horizontal overlays, and the right price axis. Body-row detection requires width near the candle's peak row density, so a long thinner wick is not absorbed into the body and its normalized wick ratio remains available to search. On price/volume-split mobile charts, a chart-height major vertical candidate may switch from a long narrow overlay color to a wider body-supported candle color. A major vertical candle is retained instead of averaged away inside its target bin. The body-classification neighborhood spans enough of the inferred candle slot to distinguish a thin full-height line from the nearby body even at the 144-point output resolution. If an adjacent sample interprets the same upper or lower wick as a full body, duplicate suppression applies the same directional test symmetrically and retains the neighboring dominant wick evidence. In the monochrome fallback, vertically repeated dense square components at the same x position are treated as floating controls and excluded. Empty bins are interpolated from nearby feature points, but quality is based on directly detected bin coverage, wick evidence, chart-region confidence, and output coverage rather than final point count alone. Contour-based candle separation remains as a secondary fallback.

Initial requests do not accept `search_options.window_size`. Image fallback always resolves candle count from the following chart evidence before choosing an internal fixed-window size:

1. OCR of a standalone candle-count badge near the chart's upper-right corner; compact near-square price-axis or current-candle markers are excluded
2. Repeating x-axis pitch derived from vertical edge energy in the price panel
3. Calendar or weekday candle count derived from interval and date range
4. Pixel candidates from colored and monochrome connected components

A badge value wins when it is consistent with the recognized time range. Without a badge, the x-axis periodic estimate is combined with the temporal estimate. When temporal evidence is absent on a price/volume-split mobile chart, the median distance between detected candle centers is the primary physical pitch only when enough runs cover a material fraction of the visible chart and their gaps are consistent. Body width is not treated as candle pitch; it is retained only as a low-confidence fallback when center spacing cannot be established. Spectral and paired-edge candidates are scored against this physical estimate with its confidence, so weak width evidence cannot overrule stronger periodic evidence. This prevents merged connected components from imposing an artificial ceiling while avoiding a fixture-specific count constant. If the physical estimate is unavailable or has no nearby periodic support, the connected-component count remains a lower bound for the bounded periodic fallback. A connected-component estimate is discarded when dense candles have merged and it is materially smaller than the other evidence. The resolved count maps to the nearest supported fixed-window size among `12, 24, 48, 72, 96, 120, 144`. Plain image enlargement is not part of the default path because it does not add source information.

If all count evidence is absent or unreliable, the extractor does not probe or default to a 48-candle window. It stops before running shape strategies or candidate search and returns the image-extraction clarification contract above.

The remaining production hardening work is to expand regression fixtures for brokerage-specific panel layouts and candle color thresholds.

## 6. Local OCR Metadata Smoke Test

Prepare the locked local development environment with the development, vision, and OCR extras.

```powershell
uv sync --frozen --extra dev --extra vision --extra ocr
```

Run the smoke test with one image file.

```powershell
uv run --frozen python scripts\local_metadata_smoke.py testImg\testImg1.jpg
```

Observed result for `testImg/testImg1.jpg`:

```text
symbol: GUAUSDT
interval: 1d
date_range: 2026-04-12 09:00 ~ 2026-06-21 09:00 Asia/Seoul
confidence: 0.839
visible_time_ticks:
  - 4-12 09:00
  - 2026-05-1009:00
  - 2026-06-0709:00
```

Automated local-image regressions additionally cover Binance mobile `1h`, `4h`, and `1d` selections, compressed JPEG variants, a Korean stock chart, and an unlabeled light-theme desktop chart. Time-axis parsing first restricts candidates to numeric date/time syntax and calendar-valid month/day/time values, then ranks rows by the number of timestamps that can actually be resolved. Consequently embedded indicator labels and a larger row of price-like decimals cannot outvote a smaller real date-tick row.

Endpoint smoke:

```powershell
uv run --frozen python scripts\search_endpoint_smoke.py testImg\testImg1.jpg --repository-backend auto --metadata-backend local_ocr --intent-backend heuristic --top-k 3
```

This smoke verifies that the pipeline starts with `query.symbol=GUAUSDT`, `query.interval=1d`, `query.range_start=2026-04-12T09:00:00+09:00`, and `query.range_end=2026-06-21T09:00:00+09:00` without an OpenAI call.

The aggregate local OCR confidence remains a diagnostic summary across symbol, interval, time ticks, and date range. Field acceptance is evaluated independently. A directly read interval uses the confidence of its matching OCR/visual candidate. When the interval is inferred from date-range duration and candle count, the local extraction records a fit confidence derived from duration error and time-tick confidence; the adapter evaluates that explicit confidence instead of looking for a nonexistent OCR interval candidate. An inferred date range still requires at least two sufficiently confident time ticks. A low aggregate score adds `low_metadata_confidence` but does not discard another field whose own evidence passes the threshold. Hybrid mode routes only the still-missing fields to the OpenAI backend. Local-only mode continues with accepted fields and independently usable image-shape evidence or asks the user for clarification.

The local OCR subsystem keeps orchestration in `chart_metadata_ocr.py` and separates shared OCR types, candidate parsing, mobile-layout recognition, time-axis inference, confidence calculation, and debug-image output into dedicated feature modules. Cross-module seams use public names declared by each owning module; tests import those owners directly instead of relying on accidental facade re-exports. Debug artifacts are best-effort: directory or image-write failure is logged and never changes the metadata extraction result. Moving a rule between these modules must preserve the parser and real-image regression fixtures.

## 7. OpenAI Metadata Smoke Test

To test only OpenAI metadata extraction, set these values in `.env`.

```text
METADATA_EXTRACTOR_BACKEND=openai
OPENAI_API_KEY=...
OPENAI_METADATA_MODEL=gpt-5.5
OPENAI_REQUEST_TIMEOUT_SECONDS=20
```

Run the smoke test with one image file.

```powershell
.venv\Scripts\python.exe scripts\openai_metadata_smoke.py C:\path\to\chart.png
```

The output includes:

```text
symbol
exchange
interval
date_range
chart_type
confidence
uncertain_fields
visible_time_ticks
date_range_is_inferred
date_range_inference_reason
missing_fields
warnings
```

When `symbol + interval + date_range` are all present and the source instrument is a supported cryptocurrency, the pipeline proceeds to DB OHLCV lookup. If metadata is incomplete or the source is an external asset such as a stock, successful image-shape extraction continues with `query_source=image_extracted`. Nullable external-catalog `exchange` and `market_type` values remain unresolved rather than being coerced to Binance; Binance fallback is used only for a recognized cryptocurrency symbol identity. The server returns `needs_clarification` only when there is no usable image or when an explicit scope such as `SAME_SYMBOL_ONLY`, `EXACT_TIMEFRAME`, or `SAME_TIME_UNIT` truly requires the missing field.

Date ranges are the one field where approximate inference is allowed. If the chart interval and at least one x-axis date tick are visible, and candle spacing/count makes the visible range reasonably recoverable, the extractor may estimate `visible_start_time` and `visible_end_time`. In that case it returns `date_range_is_inferred=true` and includes `date_range_inference_reason`.

For Korean mobile stock charts, selected `일` and `주` tabs map to `1d` and `1w`. The x-axis parser accepts `YY/MM/DD` and `MM/DD`, increments the year when the month order rolls from December to January, and selects the dominant bottom tick row so annotation dates on highs or lows are not mixed into the time axis.

Source-chart metadata is preserved in both `input_pattern.sourceChart` and `search_context.sourceChart`. `sourceChart` includes `assetClass`, `instrumentName`, `symbol`, `exchange`, `interval`, `dateRange`, `instrumentType`, `chartType`, `confidence`, `visibleTimeTicks`, and `dateRangeIsInferred`. The source chart symbol and candidate search symbols are different concepts; a missing source symbol does not block the default `ANY_SYMBOL` search.

When the chart image does not explicitly show a timezone, the default timezone is `OPENAI_METADATA_TIMEZONE`. The default is `Asia/Seoul`. Daily candles shown as `09:00` in mobile Binance-style screenshots are interpreted with this default timezone.

## 8. DB OHLCV Coverage Policy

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

`QueryPreparationService` is a thin coordinator. `QuerySourceResolver` owns DB lookup, coverage, source selection, and image-shape acquisition; `QueryFeatureAssembler` owns tail alignment, feature construction, display projection, and extraction confidence. Both return internal preparation data or `PreparationFailure`, and only `SearchResponseMapper` creates external API responses. The finalized projection is stored with the prepared query. Pure DB and the DB-covered hybrid prefix use absolute OHLC wick extensions; if the visible body-price span is flat, the projection normalizes those extensions against the full OHLC high/low span instead of returning an all-`0.5` line. Ratio-only wick promotion is limited to the image-derived hybrid tail or a full image fallback. `extractionConfidence` is also finalized there: pure DB is `1.0`, hybrid confidence is weighted by DB candle count and image-tail quality, and image fallback uses image-shape quality. The response mapper only converts these prepared values into the external schema. Resolver and assembler behavior is tested through their public resolve() and assemble() contracts; the coordinator keeps both dependencies private.

This patch is not handled by immediate exchange API calls on the request path. High request volume would quickly create rate-limit and cost pressure. Exchange API backfill belongs in a separate batch/collection layer; the search-engine request path first uses image-based tail patching.

A test DB missing all May/June data is not treated as recent lag and must not be used as the DB query source. It falls through to full image fallback.

## 9. Fixed Window Feature Creation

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
72
96
120
144
```

The short-interval `5m`, `15m`, and `30m` candidate corpus is limited to Binance `BTCUSDT` and `ETHUSDT` listings for both `SPOT` and `USD_M_FUTURES`.

## 10. Primary Candidate Search

`fixed_window` uses separate tables per window size.

```text
window_size 12 -> chart_window_feature_fixed_12
window_size 24 -> chart_window_feature_fixed_24
window_size 48 -> chart_window_feature_fixed_48
window_size 72 -> chart_window_feature_fixed_72
window_size 96 -> chart_window_feature_fixed_96
window_size 120 -> chart_window_feature_fixed_120
window_size 144 -> chart_window_feature_fixed_144
```

Search defaults to pgvector L2 distance.

```sql
embedding <-> query_embedding
```

If feature tables are not available yet, the server returns `not_found` with a `feature_table_not_found` warning instead of crashing.

Feature rows are read in deterministic ranked pages. Only candidates backed by the exact `window_size` of contiguous DB candles count toward the `top_k * 10` valid-candidate target. When an incomplete window is excluded, the repository continues with the next page until the target is filled or the ranked feature rows are exhausted.

Currently supported metadata filters:

```text
exclude_symbols
market_types
timeframe_mode
symbol_mode
asset_scope
instrument_type_scope
product_form_scope
start_time_from
end_time_to
min_avg_quote_volume
min_max_quote_volume
min_total_quote_volume
min_volume_spike_ratio
```

Volume/quote-volume hard filters are applied during primary candidate search from feature-table metadata columns. `quote_volume` is denominated in the market quote asset. Temporal volume-shape similarity is handled in second-stage reranking through `volume_pattern`.

Search-scope filters are applied as candidate restrictions.

```text
symbol_mode = SAME_SYMBOL_ONLY
-> search only candidates with the query symbol

timeframe_mode = EXACT_TIMEFRAME
-> search only candidates with the query interval

timeframe_mode = SAME_TIME_UNIT
-> search only candidates in the same time unit as the query interval

asset_scope = SAME_ASSET_CLASS
-> search only candidates in the query asset class

instrument_type_scope = SAME_INSTRUMENT_TYPE
-> search only candidates with the same exact type, such as common_stock or spot_pair

product_form_scope = SAME_PRODUCT_FORM
-> search only candidates in the same cash/derivative family
```

If metadata required by the selected scope is missing, the server does not widen to an unrestricted search and returns `needs_clarification`. This rule does not apply to the default `ANY_*` scopes. Asset class, exact instrument type, and cash/derivative product form are independent filters.

For integrated search and progressive `/input-pattern`, this required-scope check runs immediately after metadata, intent, and catalog resolution and before DB candle reads or image-feature extraction. Metadata interpretation remains first because image, prompt, filename, and catalog evidence can supply the required values. Progressive `/results` validates persisted scope before reconstructing the feature or executing search.

## 11. Second-Stage Reranking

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

`db_ohlcv_with_image_tail` query source:

```text
DB OHLCV feature + recent tail structure extracted from the image
price_shape + candle_shape + wick
```

For image fallback or image tail patching, `volume_pattern` and `volatility` weights are zero because those values are not reliable end to end.

## 12. Response

Successful response:

```text
status = ok
search_profile = fixed_window
query_source = db_ohlcv | db_ohlcv_with_image_tail | image_extracted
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

When recent tail patching fails:

```text
status = not_found
query_source = db_ohlcv_with_image_tail
warning = image_tail_patch_failed
```


## 13. Pipeline observability

When monitoring is enabled, request-scoped instrumentation records actual search outcomes and stage durations
without changing search/checkpoint payloads or retry ownership. HTTP attempts include cache reuse; operation counters
only increment when the underlying service runs. Nested stages overlap and are not additive. Stage success means
no exception escaped that boundary; handled domain failures appear in operation status and warning-code metrics.
See [monitoring configuration](../monitoring/CONFIGURATION.md) and [main-server integration](../monitoring/MAIN_SERVER_INTEGRATION.md) for metric meanings, safe JSON fields, process limits and shared-stack integration.
