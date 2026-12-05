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

`request`는 UTF-8 일반 form field 또는 `application/json` file part일 수 있으며 반드시 `AnalysisSearchRequest` validation을 통과해야 한다. 누락, 중복, unknown, malformed, oversized 또는 잘못된 type의 part는 `missing_request_part`, `duplicate_image_part`, `unknown_multipart_part`, `malformed_multipart`, `unsupported_media_type` 같은 구조화된 `400`/`413`/`415` detail로 반환한다.

Progressive chart search 연동에서는 아래 단계별 endpoint를 우선 사용한다.

```text
POST /api/v1/searches/input-pattern
Content-Type: multipart/form-data

parts:
- request: application/json part, AnalysisSearchRequest JSON
- image: optional chart image file, image/jpeg 또는 image/png
```

입력 이미지와 요청에서 표시용 `input_pattern`, 검색 재개용 `search_context`, 실제 적용된 `effective_search_options`와 hash를 먼저 만든다. Spring은 `input_pattern`을 ASSISTANT 메시지 `contentJson.inputPattern`으로 저장하고 SSE/polling snapshot에 사용한다. `search_context`는 프론트 표시용이 아니라 `/searches/results` 호출을 위해 저장하는 내부 payload다.

Spring은 최상위 `search_pipeline_version: "v1" | "v2"`를 보내며 누락은 `v1`이다. `/input-pattern`은 이를 `search_context.searchPipelineVersion`에 보존한다.

```text
POST /api/v1/searches/results
Content-Type: application/json

body:
- SearchResultsRequest
```

최상위 `search_pipeline_version`, `input_pattern`, `search_context`, `search_options`를 받아 최종 `result_set`을 반환한다. 최상위 버전은 `search_context.searchPipelineVersion`과 같아야 하며 불일치는 HTTP 409 `SEARCH_PIPELINE_VERSION_MISMATCH`다. Spring은 같은 ASSISTANT 메시지에 `contentJson.resultSet`을 추가한다.

V2는 backend가 소유하는 V52 sidecar unit과 HNSW index가 활성화된 뒤에만 Spring이 traffic을 전달해야 한다. 후보 조회는 `feature_version`, `interval_code`, 적용 가능한 복제 metadata를 가격 sidecar에 직접 적용한다. 같은 제한 후보 단계 안에서 원본 fixed feature row와 catalog를 조인해 거래량 및 asset/instrument/product 조건까지 ANN lane limit 전에 적용한다. 따라서 sidecar에는 거래량 요약을 중복 저장하지 않는다. V2 sidecar가 없거나 호환되지 않으면 `CANDIDATE_SEARCH_FAILED`를 포함한 실패 결과를 반환하며 검색엔진 서버가 해당 요청을 V1으로 자동 전환하지 않는다.

V2는 저장된 원본 식별 정보와 알려진 날짜 범위로 입력 구간 제외를 내부에서 계산하며 호출자가 보내는 effective option에는 추가하지 않는다. 후보 limit 전과 시작점 보정 후에 현물·선물 원본 중첩을 제외하고, 최종 결과에서는 같은 코인 쌍·interval의 중복 현물·선물 중 유사도가 높은 하나를 유지한다. 기존 저장 결과는 다시 쓰지 않으므로 변경된 결과를 받으려면 새로운 논리 검색을 시작해야 한다.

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
search_pipeline_version  v1 또는 v2; 누락은 v1이며 요청별로 라우팅
search_profile   검색 시 필수; MVP는 fixed_window만 지원
distance_metric  MVP는 l2만 지원; cosine은 invalid_request 반환
window_size      최초 AnalysisSearchRequest(/analysis/search, /searches, /input-pattern)에서는 거절; 차트에서 파생한 뒤 query, search_context, effective_search_options로 반환
top_k            최종 반환 결과 수, 10·20·30 중 하나; 유효한 내부 1차 후보 목표값은 top_k * 10(100·200·300)
symbol           이미지 metadata extraction으로 찾을 수 있으면 생략 가능
interval         이미지 metadata extraction으로 찾을 수 있으면 생략 가능; 지원 값은 5m, 15m, 30m, 1h, 4h, 1d, 3d, 1w
date_range       이미지 tick에서 추정할 수 있으면 생략 가능
```

요청의 모든 중첩 단계에서 알 수 없는 필드를 거절한다. JSON endpoint는 FastAPI validation으로 HTTP 422를 반환하고, multipart endpoint는 잘못된 `request` part를 HTTP 400 `invalid_request_json`으로 감싼다. datetime에는 timezone offset이 있어야 하며 내부에서는 UTC로 정규화하고 종료 시각은 시작 시각보다 뒤여야 한다. 검색 수치에는 NaN/Inf를 허용하지 않으며 rerank weight는 음수가 아니고 적어도 하나는 0보다 커야 한다.

Multipart 검증 오류 상세에는 오류 유형, 필드 위치, 메시지를 포함하고 원본 입력과 내부 예외 context는 제외한다. 날짜 범위와 가중치 검증 실패에도 동일하게 직렬화 가능한 HTTP 400 응답을 반환한다.

V1 rerank 기본값은 `price_shape=0.30`, `candle_shape=0.30`, `wick=0.20`, `volume_pattern=0.15`, `volatility=0.05`다. V2 기본값은 순서대로 `0.82`, `0.07`, `0.07`, `0.02`, `0.02`다. 0을 포함해 명시적으로 전달한 필드는 그대로 보존한다.

`5m`, `15m`, `30m`은 Binance `BTCUSDT`, `ETHUSDT`의 `SPOT`, `USD_M_FUTURES`만 지원한다.

## 3. 검색 필터

현재 지원하는 필터:

```text
market_types            후보 시장 목록(예: USD_M_FUTURES, SPOT). 순서는 무관하며 가상자산 원본 시장은 식별된 sourceChart 상품 분류를 따른다.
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

원본 식별자는 해석된 catalog 값을 보존하며 외부 종목은 미확정 값을 null로 유지할 수 있다. [시장 식별 정책](../../market_data/POLICY_ko.md).

위 제한 조건에 필요한 query metadata를 식별하지 못하면 조용히 전체 검색으로 넓히지 않는다. 서버는 `needs_clarification`과 `missing_fields`를 반환한다. 예를 들어 `SAME_SYMBOL_ONLY`인데 symbol을 모르면 `symbol`, `SAME_INSTRUMENT_TYPE`인데 정확한 상품 유형을 모르면 `instrument_type`, `SAME_PRODUCT_FORM`인데 현물·파생 구분을 모르면 `product_form`을 요청한다.

공개 `missing_fields`는 언어 중립적인 닫힌 집합 `symbol`, `timeframe`, `asset_class`, `instrument_type`, `product_form`, `image`만 사용한다. Integrated와 progressive 응답 모두 `timeframe`을 사용하며 기존 integrated 값 `interval`은 더 이상 반환하지 않는다. Metadata extractor 내부에서는 계속 `interval`, `date_range`를 추적할 수 있다. 요청에 date range도 없고 query pattern을 복원할 이미지도 없으면 내부 명칭 `date_range` 대신 공개 clarification 필드 `image`를 반환한다.

Spring과 프론트엔드는 MVP 연동에서 위 필드명과 의미를 고정 계약으로 취급한다. `warnings[].message`는 optional 진단 정보이며 다국어 표시나 분기 계약이 아니다. 클라이언트는 `status`, `warnings[].code`, `missing_fields`만으로 처리해야 한다.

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

V2 이미지 단독 체크포인트의 `imagePriceChannels`에는 시가·고가·저가·종가 순서로 길이가 같은 네 배열이 들어간다. 네 배열의 공통 세로축은 0~1이며 길이는 `windowSize`와 다를 수 있다. 온전한 실측 곡선은 `chart-search-image-turn-v1`을 사용한다. 누락 위치를 처리한 곡선은 `chart-search-observed-slots-v1`과 `imagePriceMask`를 함께 쓴다. `true`는 다음 OHLC 관측값 하나에 대응하고 `false`는 해당 봉의 시간 위치만 차지한다. 마스크는 16~512칸이고 양 끝을 실측해야 한다. 전체의 85% 이상, 최소 16개 관측값이 있어야 하며 시간축을 여덟 구간으로 나눴을 때 각 구간에 관측값이 필요하다. 실측 가격이 없는 체크포인트는 `chart-search-context-v1`을 쓴다. Spring은 JSON 전체를 보존하며 혼합 배포 중에는 각 형식을 지원하는 서버에서 읽어야 한다.

이 예시의 `featureVector` 배열은 축약했다. 실제 길이는 정확히 `windowSize * 4`이며 window size 48이면 192개 값이다. Request/response validation이 이 차원을 강제한다.

`input_pattern.points`는 전체 검색 feature와 구별되는 표시 데이터다. 투영 정책: [입력 패턴 준비](../../query_preparation/POLICY_ko.md).

`/searches/results`에서 `search_context`는 필수이며, 검색엔진 서버는 body와 wick 채널을 포함한 전체 `featureVector`를 사용한다. Spring은 `/input-pattern`이 반환한 `effective_search_options`를 `search_options`로 그대로 전달하고 같은 최상위 `search_pipeline_version`을 반복한다. 파이프라인 버전, canonical options hash, feature/context version 불일치는 각각 HTTP 409 `SEARCH_PIPELINE_VERSION_MISMATCH`, `SEARCH_OPTIONS_MISMATCH`, `FEATURE_VERSION_MISMATCH`, `CONTEXT_SCHEMA_VERSION_MISMATCH`로 반환한다.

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

두 단계는 각각 `chart-search:{requestId}:input-pattern`, `chart-search:{requestId}:results` 형식의 `Idempotency-Key`를 필수로 사용한다. Redis는 실행 전 `IN_PROGRESS`를 원자적으로 획득하며 완료 HTTP 200 JSON을 1시간 저장한다. 실행 중 중복은 HTTP 409 `REQUEST_IN_PROGRESS`, key/payload 충돌은 HTTP 409 `IDEMPOTENCY_KEY_REUSED`, Redis 장애는 HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`이다. 실행 TTL은 60초이고 `REQUEST_IN_PROGRESS`와 503에는 `Retry-After`가 포함된다. 상세 key 구조와 cache 정책은 [PROGRESSIVE_ENDPOINTS_FOR_SPRING_ko.md](PROGRESSIVE_ENDPOINTS_ko.md)를 따른다.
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
  missing_chart_metadata와 표준 필드 목록을 기준으로 필요한 입력을 요청한다.
  warnings[].message를 파싱하거나 missing_fields의 interval/date_range를 기대하지 않는다.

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

## 로컬 차트 이미지 검증

`/searches`와 `/searches/input-pattern`은 첨부된 이미지가 있으면 메타데이터·검색 의도 해석과 시장 DB 접근 전에 로컬 검증을 실행한다. 요청 필드가 완전하거나 파일명이 차트처럼 보여도 검증을 건너뛰지 않는다. 이미지 없는 JSON 요청은 기존 메타데이터 기반 흐름을 유지한다. progressive 실행 소유권은 검증 전에 획득하며 완료된 거절 응답도 기존 멱등성 캐시에 저장한다. 검증기는 외부 AI를 호출하지 않는다.

아래는 HTTP 200 도메인 응답이며 multipart 형식 오류나 인프라 HTTP 오류와 구분한다.

| 조건 | status | warnings[].code | 클라이언트 처리 |
| --- | --- | --- | --- |
| 로컬 캔들 근거 부족: 단색·비차트·판별하기 어려운 이미지 등 | needs_clarification | image_replacement_required | code를 기준으로 이미지 재첨부 안내를 현지화 |
| 이미지 바이트 디코딩 실패 | needs_clarification | image_candle_extraction_failed | 읽을 수 있는 이미지 재첨부 요청 |
| 로컬 검증 의존성·실행 오류 | failed | image_validation_failed | 재시도 안내. 사용자 이미지를 잘못된 입력으로 단정하지 않음 |
| 캔들 확인 후 이미지 특징 추출 실패·낮은 품질 | needs_clarification | image_candle_extraction_failed / low_image_quality | 차트 특징 판독이 어렵다고 안내하고 선명한 이미지 요청 |

이미지 교체 응답은 `missing_fields=["image"]`이며 검증 실행 오류의 missing_fields는 비어 있다. 거절 시 input pattern, checkpoint, 검색 결과를 생성하지 않으며 OCR·검색 의도 해석·DB 조회·랭킹 전에 중단한다. 캔들이 확인되고 메타데이터가 충분하면 DB 캔들을 사용할 수 있다. 이미지 특징을 사용하지 않는 DB 경로까지 이미지 특징 추출 성공을 요구하지는 않는다.

판별 근거와 구현 한계는 [이미지 검증 정책](../../chart_interpretation/POLICY_ko.md)에 정의한다.

Spring은 status, missing_fields, warning code를 프론트에 전달하고 input-pattern이 non-ok이면 progressive 진행을 중단해야 한다. 프론트는 code를 기준으로 사용자 문구를 직접 현지화하고 optional 진단 message를 분기에 사용하지 않으며, 성공한 checkpoint가 없으면 `/results` 요청을 제공하거나 실행하지 않는다.

## 계정 등급별 자연어 정책

모든 검색 요청의 최상위에 `account_tier: "FREE" | "PAID"`를 받는다. `/searches`와 `/searches/input-pattern`의 multipart `request` JSON, `/analysis/search`와 `/searches/results`의 JSON body에 동일하게 적용한다. 누락은 `FREE`이며 명시적 null, 소문자, 그 외 값은 요청 검증에서 거절한다. 등급은 신뢰하는 Spring 요청 처리에서 전달하며 prompt, 공급자 출력, 검색 옵션에서 추론하거나 변경하지 않는다.

FREE는 로컬로 처리하고 PAID는 설정된 제공자 사용을 허용한다. 적용하지 않은 조건은 명시적 옵션을 조용히 바꾸지 않고 경고로 알린다. 지원 표현과 경고 우선순위: [검색 의도 정책](../../search_intent/POLICY_ko.md).

통합 응답과 `/input-pattern`에서 입력 경고를 반환한다. Spring은 이를 checkpoint와 함께 저장해 최종 결과와 재조회까지 유지한다. `/results`는 원문을 받지 않아 입력 경고를 재생성하지 않는다. 응답 DTO, `search_context`, effective options hash 계산식은 유지하며 계정 등급은 검색 옵션에 포함하지 않는다.

## 단계별 계정 등급 오류

HTTP 409 `ACCOUNT_TIER_MISMATCH`는 등급 변경을 거절한다. HTTP 409 `ACCOUNT_TIER_CONTEXT_MISSING`이면 새 입력 단계 요청이 필요하다. Redis 오류·손상은 HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`이다. [체크포인트와 재시도 정책](../POLICY_ko.md).

## 요청별 검색엔진

`search_pipeline_version`은 호환성을 위해 유지하는 wire 필드명이며, 값은 확장 가능한 소문자 엔진 ID다. 서비스는 이 ID를 `search_context.searchPipelineVersion`에 보존하고 results 단계에서 같은 ID인지 검증한다. V1과 V2를 명시적으로 등록한다. Spring은 필요한 backend artifact가 활성화된 뒤 V2를 선택하며, 다른 runtime 추가는 별도 명시적 등록이 필요하다.

형식은 유효하지만 등록되지 않은 엔진 ID는 공급자 호출이나 후보 조회 전에 HTTP 200과 도메인 상태 `invalid_request`, `invalid_search_option` 경고를 반환한다. 다른 엔진으로 자동 대체하지 않는다. Progressive 키·계정 등급·체크포인트 충돌의 기존 HTTP 오류 우선순위는 유지한다.

[영문 문서](../../../../eng/search-engine/application/integration/API_CONTRACT.md)

### 후보 실패 원인과 후속 계약

현재 응답은 `warnings[].code=candidate_search_failed`와 기존 `code/message` warning 형태를 유지한다. 이 code만으로 repository timeout·접근 불가·잘못된 응답을 구별할 수 없다. 검색 실행 결과와 구조화 진단에는 typed repository 원인(`failure_reason=repository_timeout|repository_unavailable|repository_invalid_response`)을 보존한다. 원본 예외·SQL·자격 증명은 응답에 넣지 않는다. repository timeout은 statement 취소·pool 획득 timeout·시간 예산 소진일 수 있으므로 네트워크 단절로 단정하면 안 된다.

후속 계약안은 선택적 `warnings[].reason`으로 위의 제한된 원인 값을 전달하는 것이다. **이번 구현은 해당 필드를 응답하지 않는다.** 현재 Spring warning DTO는 code/message만 선언하고 알 수 없는 필드를 엄격하게 처리한다. 응답 필드 추가 전에 DTO 수용·저장·재조회·공개 오류 매핑을 함께 조정해야 한다. reason이 없는 기존·캐시 응답에는 일반 오류 fallback을 유지한다. 별도 Spring 전달사항을 참고하며 진단 message를 파싱하지 않는다.
