# Spring 연동용 Progressive 차트 검색 Endpoint

이 문서는 Spring 메인서버가 FastAPI 검색엔진 서버를 단계별로 호출하기 위한 endpoint 계약만 정리한다.

프론트와 직접 통신하는 주체는 Spring이다. 검색엔진 서버는 SSE, polling, 채팅 메시지 저장, 토큰/과금, 사용자 인증을 담당하지 않는다.

## 권장 호출 순서

```text
1. Spring -> Search Engine: POST /api/v1/searches/input-pattern
2. Search Engine -> Spring: input_pattern + search_context 반환
3. Spring: input_pattern 저장, ASSISTANT contentJson.inputPattern 갱신, SSE 발행
4. Spring -> Search Engine: POST /api/v1/searches/results
5. Search Engine -> Spring: result_set 반환
6. Spring: 기존 inputPattern 유지, contentJson.resultSet 추가, SSE 발행
```

## 1. 입력 패턴 분석

```http
POST /api/v1/searches/input-pattern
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
    "window_size": 48,
    "distance_metric": "l2",
    "top_k": 20
  }
}
```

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
    "featureVector": [0.0, 0.12, 0.04, 0.05]
  },
  "warnings": [],
  "missing_fields": []
}
```

Spring 처리:

```text
chart_search_request.input_pattern_json = input_pattern
chart_search_request.search_context_json = search_context
chart_search_request.stage = INPUT_PATTERN_READY
assistant.contentJson.inputPattern = input_pattern
SSE chart-search 발행
```

`input_pattern`은 프론트 표시용이다. `extractionMethod`는 `database`, `database_with_image_tail`, `image_fallback` 중 하나이며 각각 DB 원본 사용, DB 원본과 이미지 tail 보강 혼합, 이미지 인식 fallback 사용을 뜻한다. 프론트는 이 필드로 데이터 출처 배지를 표시한다. `search_context`는 프론트 표시용이 아니라 다음 `/results` 호출을 위한 내부 payload다. `assetClass`, `market`, `exchange`, `instrumentType`은 가능한 경우 `market_symbol` catalog 기준으로 결정한다. `BTC`처럼 quote가 없는 base symbol은 catalog 후보를 조회해 보정하며, 명시 힌트가 없으면 quote 우선순위는 `USDT > USDC > USD > FDUSD > BUSD > BTC > ETH`다. 외부 catalog row의 `exchange`, `market_type`은 nullable일 수 있으며 해석할 수 없는 값은 nullable 상태로 유지한다. 임의의 Binance identity를 만들지 않고, 심볼 자체에서 지원되는 가상화폐 market identity를 확인할 수 있을 때만 Binance fallback을 적용한다.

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

`search_context`는 `/input-pattern` 응답에서 받은 값을 그대로 넘긴다. `search_context`는 필수다. 누락되면 `/results` 요청은 유효하지 않은 요청으로 처리된다. 검색엔진 서버는 `search_context.featureVector`를 사용하며, `input_pattern.points`만으로 검색을 재구성하지 않는다. `request_id`, `searchProfile`, `distanceMetric`, `windowSize`는 `search_context`와 요청의 `search_options`가 서로 일치해야 한다. `featureVersion`은 현재 배포된 검색엔진 서버의 feature version과 일치해야 하며, 오래됐거나 호환되지 않는 context는 검색 전에 `status=invalid_request`로 반환한다. `querySource`가 `db_ohlcv`이면 `/results`는 `rangeStart`, `rangeEnd`로 query candle을 다시 조회해 reranking에 사용한다.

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
      "message": "required chart metadata is missing"
    }
  ],
  "missing_fields": ["symbol", "interval", "date_range"]
}
```

Spring은 이를 프론트의 `NEEDS_INPUT` 상태로 매핑할 수 있다.

## 5. Listing ID

각 결과의 정식 식별자는 `candidateListing`이다. 검색과 랭킹은 매칭된 후보의 이 객체를 응답까지 그대로 보존하며, `sourceChart`의 식별 정보를 복사하거나 응답 조립 단계에서 Binance 기본값을 만들지 않는다. `chartTarget.listingId`는 반드시 `candidateListing.listingId`와 같아야 한다.

현재 Binance catalog의 listing ID 예시는 다음과 같다.

```text
USD_M_FUTURES  -> binance-perp-btcusdt
SPOT           -> binance-spot-btcusdt
COIN_M_FUTURES -> binance-coinm-perp-btcusd
```

향후 주식, ETF, 원자재 등 다른 corpus는 후보 catalog에서 자체적인 안정적 listing ID를 제공해야 한다.

## 6. 기존 호환 Endpoint

기존 endpoint는 유지한다.

```http
POST /api/v1/searches
Content-Type: multipart/form-data
```

이 endpoint는 입력 패턴 분석과 최종 검색을 한 번에 수행한다. 응답에는 기존 `query`, `results`와 함께 progressive 호환 필드인 `input_pattern`, `search_context`, `result_set`도 포함될 수 있다.

Progressive UX에서는 `/input-pattern`, `/results` 단계별 endpoint 사용을 권장한다.
