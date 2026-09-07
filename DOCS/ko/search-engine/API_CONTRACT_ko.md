# 검색엔진 API 계약

이 문서는 Spring API 서버와 프론트엔드가 FastAPI 검색엔진 서버를 호출할 때 맞춰야 하는 API 계약을 정의한다.

검색엔진 서버는 내부 서비스다. 인증, 인가, 결제, 채팅 저장, 첨부파일 소유권, 사용자에게 보이는 히스토리는 Spring API 서버 책임이다.

## 1. Endpoint

```text
POST /api/v1/searches
Content-Type: multipart/form-data

parts:
- request: application/json part, AnalysisSearchRequest JSON
- image: optional chart image file, image/jpeg 또는 image/png
```

일반 이미지 검색 요청에서는 이 endpoint를 사용한다.

`image` part는 8 MiB(8,388,608 bytes), decode 후 12,000,000 pixels, 가로·세로 각 4,096 pixels를 초과할 수 없다. 전체 multipart 요청은 설정된 image 최대값에 multipart overhead 1 MiB를 더한 한도 안에서 streaming하며 raw body 전체를 한 번에 복사하지 않는다. body, image byte 또는 해상도 상한을 초과하면 HTTP `413`과 `MULTIPART_BODY_TOO_LARGE`, `IMAGE_TOO_LARGE` 또는 `IMAGE_DIMENSIONS_TOO_LARGE`를 반환한다.

이미지 magic bytes가 authoritative 기준이다. PNG와 JPEG signature만 허용한다. signature가 유효하면 MIME 누락이나 `application/octet-stream`은 허용하지만, 명시된 MIME이 signature와 충돌하면 `400 IMAGE_CONTENT_TYPE_MISMATCH`를 반환한다. 지원하지 않거나 손상된 image header는 `400 UNSUPPORTED_IMAGE_FORMAT` 또는 `INVALID_IMAGE`로 거절한다.

서버는 Starlette의 표준 RFC-aware multipart parser만 사용한다. `request`는 UTF-8 일반 form field 또는 `application/json` file part일 수 있으며 반드시 `AnalysisSearchRequest` validation을 통과해야 한다. raw boundary scan과 과거 part-name 복구 경로는 지원하지 않는다. 누락, 중복, unknown, malformed, oversized 또는 잘못된 type의 part는 `missing_request_part`, `duplicate_image_part`, `unknown_multipart_part`, `malformed_multipart`, `unsupported_media_type` 같은 구조화된 `400`/`413`/`415` detail로 반환한다.

Progressive chart search 연동에서는 아래 단계별 endpoint를 우선 사용한다.

```text
POST /api/v1/searches/input-pattern
Content-Type: multipart/form-data

parts:
- request: application/json part, AnalysisSearchRequest JSON
- image: optional chart image file, image/jpeg 또는 image/png
```

입력 이미지와 요청에서 표시용 `input_pattern`, 검색 재개용 `search_context`, 실제 적용된 `effective_search_options`와 hash를 먼저 만든다. Spring은 `input_pattern`을 ASSISTANT 메시지 `contentJson.inputPattern`으로 저장하고 SSE/polling snapshot에 사용한다. `search_context`는 프론트 표시용이 아니라 `/searches/results` 호출을 위해 저장하는 내부 payload다.

```text
POST /api/v1/searches/results
Content-Type: application/json

body:
- SearchResultsRequest
```

`input_pattern`, `search_context`, `search_options`를 받아 최종 `result_set`을 반환한다. Spring은 같은 ASSISTANT 메시지에 `contentJson.resultSet`을 추가한다.

```text
POST /api/v1/analysis/search
Content-Type: application/json

body:
- AnalysisSearchRequest
```

차트 metadata가 이미 구조화된 내부 테스트 또는 서버 간 호출에서만 사용한다.

`GET /api/v1/health`는 liveness endpoint이며 typed service, environment, application version을 반환한다. `GET /api/v1/health/readiness`는 설정된 PostgreSQL과 idempotency Redis 의존성을 모두 실제 확인한다. 설정된 모든 의존성이 응답할 때만 `200`이며, 하나라도 실패하면 `database=unreachable` 또는 `redis=unreachable`와 함께 `503`을 반환한다. 브라우저 client가 이 내부 서비스를 직접 호출하지 않으므로 application은 CORS middleware를 설치하지 않는다.

## 2. Request JSON

최소 이미지 요청:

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

Spring이 이미 알고 있는 metadata는 명시해서 보낼 수 있다.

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

Request field 규칙:

```text
request_id       필수, 앞뒤 공백 제거 후 비어 있지 않은 문자열
search_profile   검색 시 필수; MVP는 fixed_window만 지원
distance_metric  MVP는 l2만 지원; cosine은 invalid_request 반환
window_size      최초 AnalysisSearchRequest(/analysis/search, /searches, /input-pattern)에서는 거절; 차트에서 파생한 뒤 query, search_context, effective_search_options로 반환
top_k            최종 반환 결과 수, 10·20·30 중 하나; 유효한 내부 1차 후보 목표값은 top_k * 10(100·200·300)
symbol           이미지 metadata extraction으로 찾을 수 있으면 생략 가능
interval         이미지 metadata extraction으로 찾을 수 있으면 생략 가능; 지원 값은 5m, 15m, 30m, 1h, 4h, 1d, 3d, 1w
date_range       이미지 tick에서 추정할 수 있으면 생략 가능
```

요청의 모든 중첩 단계에서 알 수 없는 필드를 거절한다. JSON endpoint는 FastAPI validation으로 HTTP 422를 반환하고, multipart endpoint는 잘못된 `request` part를 HTTP 400 `invalid_request_json`으로 감싼다. datetime에는 timezone offset이 있어야 하며 내부에서는 UTC로 정규화하고 종료 시각은 시작 시각보다 뒤여야 한다. 검색 수치에는 NaN/Inf를 허용하지 않으며 rerank weight는 음수가 아니고 적어도 하나는 0보다 커야 한다.

`5m`, `15m`, `30m`은 Binance `BTCUSDT`, `ETHUSDT`의 `SPOT`, `USD_M_FUTURES`만 지원한다.

## 3. 검색 필터

현재 지원하는 필터:

```text
market_types            USD_M_FUTURES, SPOT 같은 대문자 market type
timeframe_mode          ANY_TIMEFRAME, EXACT_TIMEFRAME, SAME_TIME_UNIT
symbol_mode             ANY_SYMBOL, SAME_SYMBOL_ONLY
asset_scope             ANY_ASSET_CLASS, SAME_ASSET_CLASS
instrument_type_scope   ANY, SAME_INSTRUMENT_TYPE
product_form_scope      ANY, SAME_PRODUCT_FORM
start_time_from         candidate window_start_time이 이 timestamp 이상이어야 함
end_time_to             candidate window_end_time이 이 timestamp 이하여야 함
exclude_symbols         candidate에서 제외할 대문자 symbol 목록
min_avg_quote_volume    candidate window의 평균 quote volume 하한
min_max_quote_volume    candidate window의 최대 quote volume 하한
min_total_quote_volume  candidate window의 누적 quote volume 하한
min_volume_spike_ratio  candidate window의 volume spike ratio 하한
```

거래량/거래대금 hard filter는 feature table metadata를 기준으로 1차 후보 검색에서 적용한다. `quote_volume` 단위는 market quote asset 기준이다. 예를 들어 `BTCUSDT`는 USDT 기준이고, 사용자가 원화 기준 금액을 자연어로 입력한 경우에는 별도 환율 변환 정책이 필요하다.

거래량의 시간적 모양 유사도는 hard filter가 아니라 2차 reranking의 `volume_pattern` 점수에서 반영한다.

검색 범위 필터 처리:

```text
timeframe_mode = ANY_TIMEFRAME
  지원하는 모든 interval 후보를 검색한다.

timeframe_mode = EXACT_TIMEFRAME
  query 차트와 동일한 interval 후보만 검색한다.

timeframe_mode = SAME_TIME_UNIT
  query 차트와 같은 시간 단위 후보만 검색한다. 5m/15m/30m는 minute, 1h/4h는 hour, 1d/3d는 day, 1w는 week 단위로 묶는다.

symbol_mode = SAME_SYMBOL_ONLY
  query 차트에서 식별한 symbol과 같은 symbol 후보만 검색한다.

asset_scope = SAME_ASSET_CLASS
  query 차트와 같은 자산군 후보만 검색한다. 현재 검색엔진 corpus는 crypto 기준이므로 crypto query에서는 추가 축소 없이 같은 자산군으로 취급한다.

instrument_type_scope = SAME_INSTRUMENT_TYPE
  common_stock, spot_pair, perpetual_future 같은 정확한 상품 유형이 같은 후보만 검색한다.

product_form_scope = SAME_PRODUCT_FORM
  현물성(cash)/파생(derivative) 상위 분류가 같은 후보를 검색한다. asset_scope가 ANY_ASSET_CLASS이면 보통주와 가상화폐 현물쌍은 둘 다 cash이므로 함께 검색할 수 있고, 무기한선물은 derivative이므로 제외된다.
```

`assetClass`, `instrumentType`, `productForm`은 서로 독립된 분류축이다. 대표 조합은 `equity/common_stock/cash`, `crypto/spot_pair/cash`, `crypto/perpetual_future/derivative`다.

위 제한 조건에 필요한 query metadata를 식별하지 못하면 조용히 전체 검색으로 넓히지 않는다. 서버는 `needs_clarification`과 `missing_fields`를 반환한다. 예를 들어 `SAME_SYMBOL_ONLY`인데 symbol을 모르면 `symbol`, `SAME_INSTRUMENT_TYPE`인데 정확한 상품 유형을 모르면 `instrument_type`, `SAME_PRODUCT_FORM`인데 현물·파생 구분을 모르면 `product_form`을 요청한다.

Spring과 프론트엔드는 MVP 연동에서 위 필드명과 의미를 고정 계약으로 취급한다.

## 4. Response Shape

공통 응답:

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

`input_pattern`, `search_context`, `result_set`은 progressive 연동을 위한 선택 필드다. 기존 클라이언트는 `query`와 `results`를 계속 사용할 수 있다.

입력 패턴 응답:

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

이 예시의 `featureVector` 배열은 축약했다. 실제 길이는 정확히 `windowSize * 4`이며 window size 48이면 192개 값이다. Request/response validation이 이 차원을 강제한다.

`input_pattern.points`는 검색과 동일한 query source에서 만든 프론트 표시용 데이터다. 순수 DB source는 authoritative OHLCV의 log close를 resample하고, 꼬리의 절대 log-price 확장이 보이는 몸통 가격 범위에서 충분히 클 때만 표시 선에 포함한다. 몸통 가격 범위가 0이면 실제 꼬리가 모두 `0.5`로 사라지지 않도록 전체 OHLC high/low 범위를 정규화 span으로 사용한다. 여러 원본 candle이 같은 표시 bin으로 축소되면 순회 순서가 아니라 정규화한 절대 확장이 가장 큰 꼬리를 선택한다. Hybrid source는 DB가 담당하는 앞 구간에는 이 authoritative 정책을 적용하고 이미지에서 보강한 tail 구간에만 비율 기반 꼬리 승격을 허용한다. 이미지 fallback source는 4채널 candle feature를 투영한다. 비율 기반 image point에서는 지배적인 윗꼬리나 아랫꼬리가 있으면 위쪽 또는 아래쪽 여백을 확보하고 그 극값을 `1.0` 또는 `0.0`으로 포함한다. 약한 비율 후보는 승격하지 않고 같은 실제 꼬리가 인접 bin에 걸쳐 검출되면 가장 강한 bin 하나로 합친다. `/searches/results`에서 `search_context`는 필수이며, 검색엔진 서버는 body와 wick 채널을 포함한 전체 `featureVector`를 사용한다. Spring은 `/input-pattern`이 반환한 `effective_search_options`를 `search_options`로 그대로 전달한다. 하나의 typed progressive-contract validator가 request/context 불변식을 모두 판정하고 HTTP와 domain 계층은 그 결과를 각 응답 형식으로 변환만 한다. V2 계약은 canonical options hash 불일치를 HTTP 409 `SEARCH_OPTIONS_MISMATCH`, feature/context version 불일치를 각각 HTTP 409 `FEATURE_VERSION_MISMATCH`, `CONTEXT_SCHEMA_VERSION_MISMATCH`로 반환한다.

`input_pattern.extractionMethod`는 프론트 표시용 데이터 출처다. 새 클라이언트는 이 값을 사용해 DB 원본, DB 원본과 image tail의 혼합, 이미지 fallback 중 어느 경로인지 표시한다. `input_pattern.extractionConfidence`는 최종 패턴 자체의 신뢰도다. 순수 authoritative DB 패턴은 `1.0`, hybrid 패턴은 DB 구간과 이미지 품질을 candle 수로 가중한 값, 일반 image fallback은 image shape 품질 점수를 사용한다. Metadata OCR 신뢰도는 `input_pattern.sourceChart.confidence`에 별도로 남으며 DB에서 성공적으로 복원한 패턴 신뢰도를 낮추지 않는다. 기존 내부 검색 계약인 `search_context.querySource`는 그대로 유지한다.

`assetClass`, `market`, `exchange`, `instrumentType`, `listingId`는 가능한 경우 `market_symbol` catalog 기준으로 결정한다. 예를 들어 이미지 source가 TradingView여도 `BTCUSDT`가 catalog에서 Binance crypto market으로 확인되면 `assetClass=crypto`, `exchange=BINANCE`로 반환한다. `BTC`처럼 quote asset이 없는 base symbol은 catalog 후보를 조회해 보정하며, 명시 힌트가 없으면 기본 quote 우선순위는 `USDT > USDC > USD > FDUSD > BUSD > BTC > ETH`다. 외부 종목의 catalog `exchange`, `market_type`은 nullable이다. 해석할 수 없는 값은 nullable 상태로 유지하며 임의의 Binance identity를 만들지 않는다. 심볼 자체에서 지원되는 가상화폐 market identity를 확인할 수 있을 때만 Binance fallback을 적용한다.

검색 결과 응답:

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

`listingId`는 Spring market catalog 포맷인 `binance-perp-btcusdt` 계열을 사용한다. 현재 매핑은 `USD_M_FUTURES -> perp`, `SPOT -> spot`, `COIN_M_FUTURES -> coinm-perp`다.

0건 결과는 progressive 응답에서 실패로 보지 않고 아래처럼 표현한다.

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

`feature_version`은 DB feature table의 version과 반드시 일치해야 한다. V2 progressive 요청의 오래되거나 호환되지 않는 `search_context.featureVersion`은 후보 검색 전에 HTTP 409 `FEATURE_VERSION_MISMATCH`로 거절한다. 현재 version은 아래와 같다.

```text
chart-window-v1
```

## Progressive V2 멱등성 계약

두 단계는 각각 `chart-search:{requestId}:input-pattern`, `chart-search:{requestId}:results` 형식의 `Idempotency-Key`를 필수로 사용한다. Redis는 실행 전 `IN_PROGRESS`를 원자적으로 획득하며 완료 HTTP 200 JSON을 1시간 저장한다. 실행 중 중복은 HTTP 409 `REQUEST_IN_PROGRESS`, key/payload 충돌은 HTTP 409 `IDEMPOTENCY_KEY_REUSED`, Redis 장애는 HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`이다. 실행 TTL은 60초이고 `REQUEST_IN_PROGRESS`와 503에는 `Retry-After`가 포함된다. 상세 key 구조와 cache 정책은 `PROGRESSIVE_ENDPOINTS_FOR_SPRING_ko.md`를 따른다.
Progressive HTTP 계약·인프라 오류는 아래 typed JSON body를 사용하며 생성된 OpenAPI 문서의 HTTP 400, 409, 503 응답으로 선언한다. 이 오류는 `status`가 `ok`, `needs_clarification`, `invalid_request`, `not_found`, `failed`인 정상 HTTP 200 도메인 응답과 구분한다.

`{"status":"error","error":{"code":"MACHINE_READABLE_CODE","message":"사람이 읽을 수 있는 상세 설명"}}`


Progressive V2 checkpoint, version/options 검증과 stage별 Idempotency-Key 계약은 항상 활성화된다. Header가 없으면 HTTP 400 `IDEMPOTENCY_KEY_REQUIRED`를 반환하며, 수락된 모든 progressive 요청은 Redis 멱등성을 사용한다.
## 5. Status 처리

```text
ok
  검색이 완료되었고 결과를 보여줄 수 있다.

needs_clarification
  필수 metadata가 부족하다. Spring/frontend는 missing_fields 기준으로 보완을 요청한다.

invalid_request
  검색 옵션 또는 request 값이 지원되지 않는다.

not_found
  검색은 실행되었지만 사용 가능한 candidate/result가 없다.

failed
  예상하지 못한 내부 오류 또는 외부 의존성 실패다.
```

## 6. Query Source 값

```text
db_ohlcv
  DB OHLCV candle로 query feature를 만들었다.

db_ohlcv_with_image_tail
  DB coverage는 최소 기준을 충족하지만 tail interval이 없어 제출 이미지에서 누락 구간을 보강했다.

image_extracted
  DB coverage가 없거나 부족해서 이미지에서 추출한 차트 구조로 query feature를 만들었다.
```

프론트 표시용 `input_pattern.extractionMethod` 매핑:

```text
database
  실제 DB OHLCV만 사용했다. querySource = db_ohlcv

database_with_image_tail
  DB OHLCV를 기본으로 사용하고 누락 tail 구간을 이미지로 보강했다. querySource = db_ohlcv_with_image_tail

image_fallback
  DB 데이터가 없거나 coverage가 부족해 이미지 인식 기반 fallback을 사용했다. querySource = image_extracted
```

## 7. Spring이 처리해야 하는 Warning Code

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

중요 처리 규칙:

```text
needs_clarification + missing_fields
  사용자 또는 Spring 쪽 context에서 symbol, interval, date_range를 보완한다.

failed + metadata_extraction_failed
  metadata 추출이 실패했고 계속 진행할 수 있는 구조화 metadata도 남지 않았다.
  요청 또는 파일명 metadata가 이미 충분하면 warning을 보존하고 검색을 계속할 수 있다.

failed + market_symbol_lookup_failed / market_data_lookup_failed
  필수 market symbol 또는 원본 candle 저장소 조회가 실패했다.

failed + candidate_search_failed / ranking_failed
  후보 조회 또는 예상 가능한 ranking 데이터 검증이 실패했다.

not_found + feature_table_not_found
  요청한 window size/version의 feature table이 없다.

not_found + image_tail_patch_failed
  자동으로 전체 image_extracted fallback 재시도하지 않는다. 요청 경로는 의도적으로 여기서 멈춘다.

ok + db_ohlcv_partial_coverage + image_extracted_fallback
  DB coverage는 부족했지만 이미지 fallback으로 후보를 찾았다.

ok + db_ohlcv_recent_lag + image_tail_patched
  최근 DB 수집 지연을 이미지로 보강했고 검색이 완료되었다.
```

## 8. 아직 계약 안정화 전인 품질 작업

아래 영역은 MVP 수준으로 구현되어 있으며, 운영 품질 판단 전에 고도화가 필요하다.

Reranking:

```text
price_shape, candle_shape, wick, volume_pattern, volatility는 현재 MVP 공식이다.
다음 작업에서는 실제 후보 품질을 보면서 공식을 조정하고, top_k에 이상한 후보가 많이 섞이는 문제를 줄여야 한다.
```

OpenCV image extraction:

```text
현재 extraction은 OpenCV 기반 local fallback으로 chart 영역, candle 색상 근거, overlay와 fixed-window feature point를 검출하며 단일 fixture가 아니라 여러 실제 이미지·합성 회귀 테스트로 검증한다. 사용할 수 있는 shape point를 만들지 못하면 `needs_clarification`, `missing_fields=["image"]`, `image_candle_extraction_failed`를 반환한다. 품질이 낮은 point도 `low_image_quality`와 같은 clarification 상태를 반환하며 후보 검색에 전달하지 않는다. normalized pixel에서 절대 OHLC candle을 조작하지 않는다. 운영 보강 항목은 추가 거래소 UI, 사용자별 색상 반전, light/monochrome theme과 volume 영역 정책이다.
```

실제 DB 품질 테스트:

```text
feature vector가 채워진 뒤 BTCUSDT 1h, GUAUSDT 1d 등 실제 query로 테스트한다.
top_k distance ordering, 이상 후보 빈도, market filter, volume reranking 동작을 함께 확인한다.
```


## 내부 모니터링 엔드포인트

선택적 `GET /metrics`는 버전별 검색 API 밖에 둔다. `MONITORING_ENABLED=true`와 설정된 HTTP Basic 인증이
필요하며 비활성은 404, 누락·잘못된 인증은 401이다. Prometheus 텍스트 형식으로 응답하며 OpenAPI에
표시하지 않는다. 기존 검색 응답과 상태 확인 API는 유지한다. 운영 접근, 단일 워커 제한과 수집·로그
계약은 [모니터링 설정](../monitoring/CONFIGURATION_ko.md), [메인서버 연동](../monitoring/MAIN_SERVER_INTEGRATION_ko.md)에서 정의한다.

## 로컬 차트 이미지 검증

`/searches`와 `/searches/input-pattern`은 첨부된 이미지가 있으면 메타데이터·검색 의도 해석과 시장 DB 접근 전에 로컬 검증을 실행한다. 요청 필드가 완전하거나 파일명이 차트처럼 보여도 검증을 건너뛰지 않는다. 이미지 없는 JSON 요청은 기존 메타데이터 기반 흐름을 유지한다. progressive 실행 소유권은 검증 전에 획득하며 완료된 거절 응답도 기존 멱등성 캐시에 저장한다. 검증기는 외부 AI를 호출하지 않는다.

아래는 HTTP 200 도메인 응답이며 multipart 형식 오류나 인프라 HTTP 오류와 구분한다.

| 조건 | status | warnings[].code | 클라이언트 처리 |
| --- | --- | --- | --- |
| 로컬 캔들 근거 부족: 단색·비차트·판별하기 어려운 이미지 등 | needs_clarification | image_replacement_required | “차트정보를 인식할 수 없습니다. 다른 이미지를 첨부해 주세요.” 표시 |
| 이미지 바이트 디코딩 실패 | needs_clarification | image_candle_extraction_failed | 읽을 수 있는 이미지 재첨부 요청 |
| 로컬 검증 의존성·실행 오류 | failed | image_validation_failed | 재시도 안내. 사용자 이미지를 잘못된 입력으로 단정하지 않음 |
| 캔들 확인 후 이미지 특징 추출 실패·낮은 품질 | needs_clarification | image_candle_extraction_failed / low_image_quality | 차트 특징 판독이 어렵다고 안내하고 선명한 이미지 요청 |

이미지 교체 응답은 `missing_fields=["image"]`이며 검증 실행 오류의 missing_fields는 비어 있다. 거절 시 input pattern, checkpoint, 검색 결과를 생성하지 않으며 OCR·검색 의도 해석·DB 조회·랭킹 전에 중단한다. 캔들이 확인되고 메타데이터가 충분하면 DB 캔들을 사용할 수 있다. 이미지 특징을 사용하지 않는 DB 경로까지 이미지 특징 추출 성공을 요구하지는 않는다.

로컬 구조 검출기는 몸통과 중앙 꼬리가 반복되는 배치 또는 검출된 차트 영역의 조밀한 두 색상 세로 캔들 근거를 검사한다. 캔들 근거가 충분하지 않은 이미지는 모두 같은 이미지 교체 응답으로 처리하며 ‘차트 아님’과 ‘판별 불확실’을 따로 분류하지 않는다. 색상·압축·겹침·매우 가는 캔들 때문에 이미지 교체가 필요할 수도 있다. 합성 테스트와 로컬 차트 자료만으로 운영 전체 정확도를 보장하지 않는다. 이미지 검증에는 OpenCV가 필요하며 긴 변 2400픽셀과 후보 수 제한으로 처리량을 제한한다. 검증 시간은 `image_validation` 단계로 기록한다.

Spring은 status, missing_fields, warning code를 프론트에 전달하고 input-pattern이 non-ok이면 progressive 진행을 중단해야 한다. 프론트는 메시지 문자열 대신 코드로 분기하고 성공한 checkpoint가 없으면 `/results` 요청을 제공하거나 실행하지 않는다.

## 계정 등급별 자연어 정책

모든 검색 요청의 최상위에 `account_tier: "FREE" | "PAID"`를 받는다. `/searches`와 `/searches/input-pattern`의 multipart `request` JSON, `/analysis/search`와 `/searches/results`의 JSON body에 동일하게 적용한다. 누락은 `FREE`이며 명시적 null, 소문자, 그 외 값은 요청 검증에서 거절한다. 등급은 신뢰하는 Spring 요청 처리에서 전달하며 prompt, 공급자 출력, 검색 옵션에서 추론하거나 변경하지 않는다.

`FREE`는 OpenAI adapter가 설정되어 있어도 metadata와 의도 해석을 로컬에서만 처리한다. 기본 로컬 표현 범위를 벗어난 문구에는 `account_tier_restricted` 경고 하나와 “무료 계정에서는 복잡한 자연어 검색 조건을 이용할 수 없어 해당 조건은 검색에 반영되지 않았습니다.”를 반환한다. 이 경고로 검색을 중단하지 않으며 필수 입력이 있으면 일반 차트 모양 검색 결과를 반환한다. 단순 metadata 힌트는 사용하지만 복잡한 문구가 섞인 prompt로 요청된 필터나 가중치를 변경하지 않는다. 명시적인 `search_options`는 유지한다.

`PAID`는 설정된 외부 AI와 고급 해석 사용을 허용한다. 호출을 강제하거나 비활성화된 backend를 켜지는 않는다. 로컬 backend만 사용 중이면 처리하지 못한 조건에 기능 비활성 안내와 `search_intent_interpretation_failed`를 반환한다. 공급자 실패와 낮은 신뢰도는 각각의 경고 코드로 구분한다. 고급 해석에 성공하면 임시 로컬 경고를 대체한다. 실행 스키마로 표현할 수 없는 조건은 여전히 `unsupported_search_intent`로 알리며 유료 권한만으로 임의의 지표·순서 필터가 생기지는 않는다. 정성적 문구의 임계값이나 미지원 위치 조건을 추측해서 적용하지 않는다.

로컬 표현 검사는 의미 이해가 아닌 결정적 규칙이다. 등록되지 않은 단순 표현에도 제한 경고가 발생할 수 있고, 등록된 단어의 조합은 감지에서 누락될 수 있다. 심볼, 봉크기, 유효한 ISO 날짜 쌍, 기존 시장·제외·모양 강조 힌트와 일반 검색 요청 표현을 처리한다.

통합 응답과 `/input-pattern`에서 입력 경고를 반환한다. Spring은 이를 checkpoint와 함께 저장해 최종 결과와 재조회까지 유지한다. `/results`는 원문을 받지 않아 입력 경고를 재생성하지 않는다. 응답 DTO, `search_context`, effective options hash 계산식은 유지하며 계정 등급은 검색 옵션에 포함하지 않는다.

## Progressive 등급 고정

각 progressive 단계의 실행이나 캐시 응답 재사용 전에 검색 전용 Redis에서 `request_id`와 접수 등급을 원자적으로 고정·검사한다. 초기 기록은 `/input-pattern`만 만들 수 있다. 프로세스와 단계 사이에서 공유하며 prompt나 옵션 변경으로 승급할 수 없다. 요청 payload hash는 정규화된 최상위 등급을 포함하므로 누락과 명시적 FREE는 동일하다.

등급 불일치는 공급자 호출·검색·캐시 재사용 전에 HTTP 409 `ACCOUNT_TIER_MISMATCH`를 반환한다. `/results`에서 기록이 없거나 만료되면 HTTP 409 `ACCOUNT_TIER_CONTEXT_MISSING`, 기록 손상이나 Redis 장애는 HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`을 반환한다. 결과 요청의 값으로 누락된 기록을 다시 만들지 않는다. 기록이 없으면 새 논리 요청으로 입력 단계를 다시 시작한다. prompt 수정이나 접수 등급 변경도 새 요청 ID를 사용한다.

기록 TTL은 완료 응답 TTL과 진행 중 TTL의 합이며 동일 등급 검사 시 갱신한다. 사용자·계정·결제 상태는 저장하지 않는다. 계산용 checkpoint는 자체 완결성을 유지하고, 권한 일관성 확인에는 이 Redis 기록이 추가로 필요하다. 실행 버전 `account-policy-v1`로 이전 응답 캐시를 격리한다. Spring이 필드를 보내기 전에 검색서버의 수신 지원을 배포한다. 전환 시 진행 중 검색을 마치고, 등급 기록이 없는 이전 checkpoint는 새 입력 단계 요청으로 다시 만든다.
