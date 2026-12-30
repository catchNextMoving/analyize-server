# Spring 연동용 Progressive 차트 검색 Endpoint

이 문서는 Spring 메인서버가 FastAPI 검색엔진 서버를 단계별로 호출하기 위한 endpoint 계약만 정리한다.

프론트와 직접 통신하는 주체는 Spring이다. 검색엔진 서버는 SSE, polling, 채팅 메시지 저장, 토큰/과금, 사용자 인증을 담당하지 않는다.

## 권장 호출 순서

```text
1. Spring -> Search Engine: POST /api/v1/searches/input-pattern
2. Search Engine -> Spring: input_pattern + search_context + effective_search_options 반환
3. Spring: input_pattern, search_context, effective_search_options와 hash 저장 후 SSE 발행
4. Spring -> Search Engine: POST /api/v1/searches/results
5. Search Engine -> Spring: result_set 반환
6. Spring: 기존 inputPattern 유지, contentJson.resultSet 추가, SSE 발행
```

## 1. 입력 패턴 분석

```http
POST /api/v1/searches/input-pattern
Idempotency-Key: chart-search:{requestId}:input-pattern
Content-Type: multipart/form-data
```

multipart parts:

```text
request: application/json, AnalysisSearchRequest JSON
image: image/jpeg 또는 image/png
```

`request`는 기존 `/api/v1/searches`의 `request` part와 같은 구조를 사용한다. Spring의 `chart_search_request.id`를 `request_id`로 넣는 것을 권장한다.

요청 예시:

```json
{
  "request_id": "123",
  "thread_id": "10",
  "user_message_id": "20",
  "image_ref": "30",
  "prompt_text": "비슷한 차트 구간 찾아줘",
  "search_options": {
    "search_profile": "fixed_window",
    "distance_metric": "l2",
    "top_k": 20
  }
}
```

`window_size`는 최초 사용자 또는 Spring 입력값이 아니다. Search Engine이 인식하거나 조회한 차트 candle 수에서 파생해 `search_context.windowSize`와 `effective_search_options.window_size`로 반환하며, Spring은 이 파생값을 변경하지 않고 `/results`로 전달해야 한다.

응답 예시:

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
    "assetClass": "crypto",
    "instrumentType": "perpetual_future",
    "productForm": "derivative",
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
    "top_k": 20
  },
  "effective_search_options_hash": "sha256...",
  "warnings": [],
  "missing_fields": []
}
```

이 예시의 `featureVector`는 축약했다. 실제 배열 길이는 `windowSize * 4`이며 window size 48이면 192개 값이다.

Spring 처리:

```text
chart_search_request.input_pattern_json = input_pattern
chart_search_request.search_context_json = search_context
chart_search_request.effective_search_options_json = effective_search_options
chart_search_request.effective_search_options_hash = effective_search_options_hash
chart_search_request.stage = INPUT_PATTERN_READY
assistant.contentJson.inputPattern = input_pattern
SSE chart-search 발행
```

`input_pattern`은 프론트 표시용이다. `extractionMethod`는 `database`, `database_with_image_tail`, `image_fallback` 중 하나이며 각각 DB 원본 사용, DB 원본과 이미지 tail 보강 혼합, 이미지 인식 fallback 사용을 뜻한다. 프론트는 이 필드로 데이터 출처 배지를 표시한다. `extractionConfidence`는 OCR metadata가 아니라 최종 패턴 자체의 신뢰도다. 순수 DB는 `1.0`, hybrid는 DB candle 수와 image tail 품질의 가중값, image fallback은 image shape 품질을 사용한다. OCR 신뢰도는 `sourceChart.confidence`에 별도로 유지한다. DB 표시 point는 실제 OHLC의 절대 꼬리 확장을 사용하고 몸통 가격 span이 평평하면 전체 OHLC 범위를 fallback으로 사용한다. hybrid는 DB 앞 구간에 같은 정책을 적용하고 image tail은 접합한 종가를 유지한다. 전체 image fallback은 실측 이미지 표시 좌표가 있으면 사용하고 없으면 종가를 사용한다. 꼬리 비율만으로 전역 극값을 만들지 않으며 검색 vector와 checkpoint의 기존 4채널 계약은 유지한다. `search_context`는 프론트 표시용이 아니라 다음 `/results` 호출을 위한 내부 payload다. `assetClass`, `market`, `exchange`, `instrumentType`은 가능한 경우 `market_symbol` catalog 기준으로 결정한다. 요청에 지정된 `BTC`처럼 quote가 없는 base symbol은 catalog 후보를 조회해 보정하며, 명시 힌트가 없으면 quote 우선순위는 `USDT > USDC > USD > FDUSD > BUSD > BTC > ETH`다. 외부 catalog row의 `exchange`, `market_type`은 nullable일 수 있으며 해석할 수 없는 값은 nullable 상태로 유지한다. 임의의 Binance identity를 만들지 않고, 심볼 자체에서 지원되는 가상화폐 market identity를 확인할 수 있을 때만 Binance fallback을 적용한다.

거래소 없이 이미지에서만 심볼을 읽은 경우 [원본 식별 규칙](../../market_data/POLICY_ko.md#원본-식별자)에 따라 정확히 일치하는 종목이 하나일 때만 DB 캔들을 조회할 수 있다. 원본을 확정하지 못하고 이미지 추출에 성공하면 `extractionMethod=image_fallback`, `querySource=image_extracted`를 반환한다.

외부 주식 등 가상화폐 DB에 없는 원본 차트도 이미지 형상 추출에 성공하면 `status=ok`, `querySource=image_extracted`로 진행한다. 이때 `symbol`, `timeframe`, `rangeStart`, `rangeEnd`는 nullable이며 검색 범위가 `ANY_SYMBOL`/`ANY_TIMEFRAME`이면 누락 자체가 보완 요청 사유가 아니다. 원본 정보는 `input_pattern.sourceChart`와 `search_context.sourceChart`에 동일한 구조로 포함한다.

```json
{
  "sourceChart": {
    "sourceType": "image",
    "assetClass": "equity",
    "instrumentName": "온코닉테라퓨틱스",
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

## 2. 유사 구간 검색 결과 생성

```http
POST /api/v1/searches/results
Idempotency-Key: chart-search:{requestId}:results
Content-Type: application/json
```

요청 body:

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

`search_context`, `effective_search_options`, `effective_search_options_hash`는 `/input-pattern` 응답 그대로 저장하고 전달한다. Spring은 hash를 재계산하지 않는다. `/results`는 전달된 options의 canonical JSON SHA-256을 다시 계산해 `search_context.effectiveSearchOptionsHash`와 비교한다. 불일치는 HTTP 409 `SEARCH_OPTIONS_MISMATCH`다. `featureVersion` 또는 `contextSchemaVersion`이 현재 버전과 다르면 각각 HTTP 409 `FEATURE_VERSION_MISMATCH`, `CONTEXT_SCHEMA_VERSION_MISMATCH`를 반환하며 Spring은 해당 검색을 FAILED 처리한다. `querySource=db_ohlcv`이면 최신 DB candle을 다시 조회하므로 최초 실행과 재시도 결과가 달라질 수 있다. 이 재조회가 실패하면 빈 candle 목록으로 reranking하지 않고 `status=failed`, `market_data_lookup_failed`를 반환한다. 예상 가능한 ranking 데이터 불일치는 `status=failed`, `ranking_failed`를 반환한다. 성공 응답이 Redis에 완료 기록된 이후의 동일 key 재호출만 같은 응답을 재사용한다.

응답 예시:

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

Spring 처리:

```text
chart_search_request.stage = COMPLETED
chart_search_request.status = SUCCEEDED
chart_search_result_set 저장
assistant.contentJson.inputPattern 유지
assistant.contentJson.resultSet = result_set
SSE chart-search 발행
```

## 3. 0건 결과

0건 결과는 검색엔진 서버 관점에서 실패가 아니다.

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

Spring은 이를 `SUCCEEDED + resultSet.status = not_found` 또는 서비스 정책에 맞는 표시 상태로 매핑할 수 있다.

## 4. 추가 입력 필요

입력 metadata가 부족하면 `needs_clarification`을 반환한다.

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

Spring은 이를 프론트의 `NEEDS_INPUT` 상태로 매핑할 수 있다. 공개 `missing_fields`는 `symbol`, `timeframe`, `asset_class`, `instrument_type`, `product_form`, `image`로 제한하며 `interval`, `date_range`는 내부/기존 명칭이므로 반환하지 않는다. `message`는 optional 진단 정보이므로 현지화와 분기는 `status`, warning code, `missing_fields`만 사용한다.

## 종목 식별자

`candidateListing.listingId`를 사용하며 `chartTarget.listingId`도 같아야 한다. 원본 차트 식별자로 후보 식별자를 대체하지 않는다. catalog 규칙: [시장 식별](../../market_data/POLICY_ko.md).

## 6. 기존 호환 Endpoint

기존 endpoint는 유지한다.

```http
POST /api/v1/searches
Content-Type: multipart/form-data
```

이 endpoint는 입력 패턴 분석과 최종 검색을 한 번에 수행한다. 응답에는 기존 `query`, `results`와 함께 progressive 호환 필드인 `input_pattern`, `search_context`, `result_set`도 포함될 수 있다.

Progressive UX에서는 `/input-pattern`, `/results` 단계별 endpoint 사용을 권장한다.

## 재시도와 HTTP 오류

기술적 재시도에는 같은 단계 키와 payload를 사용한다. 완료 응답은 재사용한다. HTTP 409 `REQUEST_IN_PROGRESS`의 `Retry-After`를 따르고, payload가 달라지면 `IDEMPOTENCY_KEY_REUSED`로 거절한다. 누락·잘못된 키는 HTTP 400, Redis 불가 상태는 HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`이다. 정확한 필드와 코드는 [API 계약](API_CONTRACT_ko.md)을 따른다.

## 결과 개수 제한

Progressive 계약에서 `search_options.top_k`는 Spring의 최종 `resultLimit`이며 허용값은 10, 20, 30이다. 검색 서버의 유효 후보 목표값은 `top_k * 10`이며 불완전한 candle window는 개수에 포함하지 않고 이후 순위 feature row로 보충한다. `/results`는 최종 결과를 `top_k`로 잘라 그보다 많이 반환하지 않는다.

[fixture 응답 크기 관찰 기록](../../operations/RESPONSE_MEASUREMENTS_ko.md)

## 9. 멱등성 Header 계약

Progressive V2 checkpoint 필드와 HTTP 409 version/options 오류 계약은 항상 활성화된다.

두 progressive endpoint는 stage별 `Idempotency-Key`를 항상 필수로 요구한다. Header가 없거나 일치하지 않으면 OpenAI 호출 또는 주요 검색 작업 전에 거절하며, 수락된 모든 요청은 Redis 멱등성을 사용한다.

기존 통합 endpoint `/api/v1/searches`는 이 멱등성 header 계약 대상이 아니다.

Spring은 입력 단계의 `account_tier_restricted` 경고를 checkpoint와 함께 저장하고 최종 결과 표시에서도 유지한다. 이 경고만으로 `/results` 호출을 중단하지 않는다. 해당 endpoint는 원문을 받지 않아 입력 경고를 재생성하지 않는다. prompt를 변경하면 새 논리 요청 ID가 필요하다. 자세한 계약은 [backend-integration_ko.md](SPRING_INTEGRATION_ko.md)를 따른다.

### 수락된 계정 등급

수락된 등급을 저장하고 양쪽 단계와 재시도에 동일하게 전달한다. 등급 컨텍스트가 없으면 새 입력 요청이 필요하며, 등급 변경은 캐시 응답 재사용 전에 거절한다. [등급 오류 계약](API_CONTRACT_ko.md).

[영문 문서](../../../../eng/search-engine/application/integration/PROGRESSIVE_ENDPOINTS.md)
