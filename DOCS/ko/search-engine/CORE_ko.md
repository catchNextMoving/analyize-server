# 캐낵무 검색엔진 MVP 설계

이 문서는 검색엔진 서버가 MVP 단계에서 어떻게 작동해야 하는지 정의한다. 요청 해석, chart window feature 생성, vector 후보 검색, metadata filter, 원본 OHLCV 기반 reranking, 최종 응답 구성을 구현 기준으로 기록한다.

영문 쌍 문서는 `DOCS/eng/search-engine/CORE.md`와 구조를 맞춘다.

검색엔진 서버 내부 구현 순서와 OpenAI metadata extraction, DB-first query source resolution, OpenCV image fallback, source-aware reranking 세부사항은 `DOCS/ko/search-engine/PIPELINE_ko.md`에서 관리한다.

## 목적

검색엔진 서버는 사용자 이미지와 자연어/설정 입력을 바탕으로 투자자산 차트에서 구조적으로 유사한 구간을 찾는다.

목적은 사용자가 현재 시장 구조를 과거 유사 사례와 비교할 수 있게 돕는 것이다. 결과를 직접적인 매수/매도 신호처럼 제시해서는 안 된다.

## 1. 전체 검색 구조

검색은 2단계로 처리한다.

```text
1차 검색:
window feature embedding + pgvector index 기반 후보 검색

2차 검색:
후보 구간의 원본 OHLCV 조회 후 reranking
```

1차 검색은 빠르게 후보를 넓게 찾는 용도다. 최종 순위는 2차 reranking에서 결정한다.

### 검색 profile

검색 profile은 별도로 관리한다. `MULTI_SCALE` 검색 안에서 strict 검색까지 함께 처리하지 않는다.

```text
FIXED_WINDOW
- 사용자가 첨부한 봉 수와 유사한 봉 수 범위에서 검색한다.
- 기존 window_size 기반 schema를 이 profile로 유지한다.
- 같은 시간 밀도와 비슷한 진행 길이의 과거 패턴을 찾는 strict 검색이다.

MULTI_SCALE
- 시간축 스케일이 다른 패턴까지 검색한다.
- raw_window_size와 embedding_resolution을 분리한다.
- FIXED_WINDOW와 별도의 feature table, HNSW index, 품질 평가 기준을 가진다.
```

`SearchOption`은 반드시 어떤 profile로 검색할지 명시해야 한다. 두 profile을 한 요청에서 암묵적으로 섞지 않는다. 사용자가 두 검색 방식을 모두 원할 경우에도 각각 독립 실행한 뒤, 응답 조립 단계에서만 결과를 병합하거나 탭/섹션으로 나눠 보여준다.

## 2. MVP 검색 범위

MVP에서 우선 지원하는 `interval`

```text
1h
4h
1d
3d
1w
```

`FIXED_WINDOW` profile에서 우선 지원하는 `window_size`

```text
12
24
48
96
```

`FIXED_WINDOW` profile의 `window_size`별 stride는 아래 값으로 고정한다.

```text
window_size 12 -> stride 4
window_size 24 -> stride 8
window_size 48 -> stride 16
window_size 96 -> stride 32
```

`FIXED_WINDOW` 리샘플링 규칙 : 사용자 이미지에서 인식된, 또는 찾고자 하는 캔들 수를 기준으로 가장 가까운 `window_size`를 선택한다.

`MULTI_SCALE` profile은 이 `window_size`를 그대로 쓰지 않는다. 원본 구간 길이인 `raw_window_size`와 embedding 길이인 `embedding_resolution`을 분리해서 사용한다.


## 3. 이미지 차트 정보 조회/추출 방식

MVP에서는 이미지 안에 차트를 특정할 수 있는 정보가 반드시 표시되어 있다고 가정한다. 우선 추출해야 하는 정보는 아래와 같다.

```text
symbol
interval
조회 시작/종료 시각 또는 이미지에 표시된 날짜 범위
```

이미지에서 `symbol`, `interval`, 날짜/기간 정보를 인식할 수 있으면, 검색엔진 서버는 이미지 자체의 픽셀에서 가격값을 먼저 추정하지 않는다. 대신 이미지에서 읽은 메타정보를 기준으로 DB에서 구체적인 원본 OHLCV 캔들값을 조회하고, 그 값을 query chart 정보로 사용한다.

```text
이미지 내 symbol/interval/기간 인식
-> DB에서 해당 구간의 원본 OHLCV 조회
-> 조회된 캔들을 query chart source로 사용
-> window_size 매핑, 정규화, embedding 생성
```

이미지에서 필수 메타정보를 인식할 수 없고 자연어/설정으로도 보완되지 않으면 검색을 임의로 진행하지 않는다. 이 경우 `needs_clarification` 상태와 누락 필드를 반환하고, Spring API/프론트엔드가 사용자에게 필요한 정보를 다시 요청한다.

```text
예시 누락 필드:
symbol
interval
date_range
```

반대로 이미지에서 메타정보는 인식했지만 DB에 해당 캔들 데이터가 없을 수 있다. 예를 들어 지원하지 않는 심볼이거나, DB에 존재하지 않는 날짜/기간의 데이터일 수 있다. 이 경우에는 DB 조회 기반 복원을 사용할 수 없으므로 이미지 기반 차트 추출로 fallback한다.

```text
이미지 내 symbol/interval/기간 인식
-> DB 원본 OHLCV 조회
-> DB에 해당 데이터 없음
-> 이미지 픽셀 기반 캔들 수/가격 개형/몸통/꼬리/방향 추출
-> image_extracted source와 warning을 포함해 검색 진행
```

즉, query chart 정보의 우선순위는 아래와 같다.

```text
1. 이미지/설정에서 식별한 메타정보 + DB 원본 OHLCV
2. DB에 데이터가 없을 때만 이미지 기반 캔들 구조 추출
3. 필수 메타정보가 없으면 needs_clarification
```

## 4. Feature 생성 대상

원본 캔들 테이블에 직접 vector index를 걸지 않는다.

```text
원본 OHLCV 캔들
-> interval별 정렬
-> search_profile별 feature 생성 정책 적용
-> FIXED_WINDOW: window_size 단위로 구간 분할, window_size별 stride 기준 이동
-> MULTI_SCALE: raw_window_size 단위로 구간 분할, raw_window_size별 stride 기준 이동, embedding_resolution으로 리샘플링
-> window feature 생성
-> chart_window_feature 저장
-> vector index 생성
```

원본 캔들은 reranking과 차트 복원에 사용한다. 검색 대상은 `chart_window_feature`다.

## 5. Embedding v1 방식

MVP의 1차 embedding은 가격 개형과 캔들 구조 중심으로 만든다.

### 가격 변환

가격은 `log price`를 사용한다.

```text
log(close)
```

typical price를 사용할 경우 아래 값을 기준으로 한다.

```text
typical_price = (high + low + close) / 3
log(typical_price)
```

### 정규화

window 내부의 가격 스케일을 제거하기 위해 min-max normalization을 사용한다.

```text
normalized = (x - min) / (max - min)
```

### 리샘플링

인식된 캔들 수를 MVP `window_size` 중 가장 가까운 값으로 맞춘다.

```text
지원 window_size:
12, 24, 48, 96
```

예시:

```text
이미지에서 37개 캔들 인식
-> 48개 길이로 리샘플링

이미지에서 82개 캔들 인식
-> 96개 길이로 리샘플링
```

DB feature도 동일한 `window_size` 기준으로 사전 생성한다.

### FIXED_WINDOW 저장/인덱스 분리

`FIXED_WINDOW` profile에서는 `window_size`에 따라 embedding 차원이 달라진다. MVP embedding v1은 캔들 1개당 4개 feature를 사용하므로 차원은 아래처럼 계산한다.

```text
embedding_dimension = window_size * per_candle_feature_count
per_candle_feature_count = 4

window_size 12 -> 48 dimensions
window_size 24 -> 96 dimensions
window_size 48 -> 192 dimensions
window_size 96 -> 384 dimensions
```

pgvector의 vector column과 index는 고정 차원을 전제로 하므로, 서로 다른 `window_size`의 embedding을 하나의 vector column/index에 섞지 않는다.

`FIXED_WINDOW` feature 저장 구조는 `window_size`별 부모 테이블 + `interval`별 partition으로 간다. 기존 schema는 이 profile용으로 유지 가능하지만, 문서와 코드에서는 fixed profile임을 명확히 표시한다.

```text
chart_window_feature_fixed_12   # parent table, vector(48)
  -> chart_window_feature_fixed_12_1h
  -> chart_window_feature_fixed_12_4h
  -> chart_window_feature_fixed_12_1d

chart_window_feature_fixed_24   # parent table, vector(96)
  -> chart_window_feature_fixed_24_1h
  -> chart_window_feature_fixed_24_4h
  -> chart_window_feature_fixed_24_1d

chart_window_feature_fixed_48   # parent table, vector(192)
  -> chart_window_feature_fixed_48_1h
  -> chart_window_feature_fixed_48_4h
  -> chart_window_feature_fixed_48_1d

chart_window_feature_fixed_96   # parent table, vector(384)
  -> chart_window_feature_fixed_96_1h
  -> chart_window_feature_fixed_96_4h
  -> chart_window_feature_fixed_96_1d
```

검색 시에는 query의 `window_size`와 `interval`이 결정된 뒤 해당 부모 테이블의 interval partition만 조회한다. 이렇게 하면 dimension mismatch를 피하고, window 길이와 interval별 검색 품질 및 index 성능을 따로 튜닝할 수 있다.

### MULTI_SCALE 저장/인덱스 분리

`MULTI_SCALE` profile은 시간축 스케일이 다른 패턴 검색을 위한 별도 profile이다. 이 profile에서는 원본 캔들 구간 길이와 embedding 길이를 분리한다.

```text
raw_window_size        # 원본 OHLCV에서 잘라낸 실제 캔들 수
embedding_resolution  # vector로 만들기 위해 리샘플링한 길이
```

예를 들어 48봉 query와 192봉 후보가 같은 구조일 수 있으므로, 192봉 후보를 `embedding_resolution = 48`로 압축해 같은 차원의 vector로 비교할 수 있어야 한다.

```text
raw_window_size 48  -> embedding_resolution 48
raw_window_size 96  -> embedding_resolution 48
raw_window_size 192 -> embedding_resolution 48
raw_window_size 384 -> embedding_resolution 48
```

위 값들은 설명을 위한 예시일 뿐이다. `MULTI_SCALE`은 특정 raw window 쌍, 예를 들어 40봉 query와 192봉 후보만 비교하는 기능이 아니다. 어떤 query 차트가 들어오든 시간축 길이에 상관없이 유사한 구조를 찾는 것이 목적이다.

실제 검색은 `candidateRawWindowSizes`에 설정된 후보 원본 window 길이 목록 전체를 대상으로 수행한다. 이 목록은 query와 유사한 길이에 제한하지 않고, 운영 정책으로 정한 raw window grid를 사용한다.

```text
queryRawWindowSize = query의 실제 원본 캔들 수
candidateRawWindowSizes = MULTI_SCALE에서 탐색할 후보 raw_window_size 목록 전체
embeddingResolution = 서로 다른 raw_window_size를 같은 vector 차원으로 비교하기 위한 리샘플링 길이
```

`MULTI_SCALE`은 `FIXED_WINDOW` table/index를 재사용하지 않고 별도 feature table과 HNSW index를 사용한다. vector dimension은 `embedding_resolution * per_candle_feature_count`로 결정한다.

```text
chart_window_feature_multiscale_er48   # parent table, vector(192)
  -> chart_window_feature_multiscale_er48_1h
  -> chart_window_feature_multiscale_er48_4h
  -> chart_window_feature_multiscale_er48_1d
  -> chart_window_feature_multiscale_er48_3d
  -> chart_window_feature_multiscale_er48_1w
```

`MULTI_SCALE` feature row에는 최소한 아래 metadata를 저장한다.

```text
search_profile = multi_scale
raw_window_size
embedding_resolution
raw_stride
time_scale_ratio
```

`time_scale_ratio`는 후보 원본 길이와 query 원본 길이의 비율이다.

```text
time_scale_ratio = candidate_raw_window_size / query_raw_window_size
```

## 6. 1차 Embedding 포함 정보

MVP embedding v1은 캔들 1개당 4개 feature를 사용한다.

```text
price_level
signed_body_ratio
upper_wick_ratio
lower_wick_ratio
```

### price_level

가격 개형을 표현한다.

```text
log(close)
```

또는 typical price를 사용할 경우:

```text
typical_price = (high + low + close) / 3
log(typical_price)
```

이후 window 내부 min-max normalization을 적용한다. 즉 전체 가격 흐름 모양을 보는 값이다.

### signed_body_ratio

몸통 크기와 양봉/음봉 방향을 함께 표현한다.

```text
signed_body_ratio = (close - open) / (high - low)
```

양봉이면 양수, 음봉이면 음수다.

```text
큰 양봉 -> +0.8
작은 양봉 -> +0.2
작은 음봉 -> -0.2
큰 음봉 -> -0.8
```

### upper_wick_ratio

윗꼬리 비율을 표현한다.

```text
upper_wick_ratio = (high - max(open, close)) / (high - low)
```

### lower_wick_ratio

아랫꼬리 비율을 표현한다.

```text
lower_wick_ratio = (min(open, close) - low) / (high - low)
```

거래량은 1차 embedding에는 당장 포함하지 않는다.

이유:

```text
이미지에 거래량 영역이 없을 수 있음
거래량 추출 정확도가 낮을 수 있음
embedding 차원과 인덱스 용량이 증가함
거래량은 filter/reranking에서 더 유연하게 반영 가능
```

## 7. 거리 계산

1차 vector search의 거리 metric은 우선 `L2 distance`를 기본값으로 사용한다.

비교 후보:

```text
L2 distance
cosine distance
```

MVP에서는 L2 distance를 기본값으로 두고, exact search 기준 결과와 비교해 품질을 검증한다. cosine distance는 이후 비교 실험 대상으로 남긴다.

## 8. Vector Index

pgvector 기반으로 시작한다.

```text
HNSW 사용
실제 HNSW index는 interval partition마다 생성
IVFFlat은 필요 시 비교 실험 대상으로만 유지
```

부모 테이블 전체에 하나의 vector index를 두지 않는다. 각 profile의 부모 테이블 아래 `interval` partition마다 별도 HNSW index를 만든다.

```text
chart_window_feature_fixed_12_1h          -> HNSW index
chart_window_feature_fixed_12_4h          -> HNSW index
chart_window_feature_fixed_12_1d          -> HNSW index
chart_window_feature_multiscale_er48_1h   -> HNSW index
...
```

1차 검색은 최종 결과가 아니라 후보 추출 단계이므로 `topK`를 넉넉히 가져온다.

```text
topK 후보:
500 ~ 3000 사이에서 실험
```

## 9. Metadata Filter

거래량, 거래대금, 기간, 심볼 조건은 embedding이 아니라 metadata filter로 처리한다.

feature 테이블에 저장할 요약값:

```text
market_type
symbol
interval
search_profile
window_size              # FIXED_WINDOW
raw_window_size          # MULTI_SCALE
embedding_resolution     # MULTI_SCALE
start_time
end_time
feature_version

price_change_pct
volatility

avg_quote_volume
max_quote_volume
total_quote_volume
volume_spike_ratio
volume_trend_slope
```

예시 조건:

```text
거래대금 100억 이상
최근 1년만
특정 심볼 제외
거래량 spike 있는 구간만
```

## 10. 자연어 / 설정 처리

자연어와 UI 설정은 검색 옵션 객체로 변환한다.

`FIXED_WINDOW` 예시:

```json
{
  "searchProfile": "fixed_window",
  "interval": "1h",
  "windowSize": 48,
  "distanceMetric": "l2",
  "topK": 1500,
  "filters": {
    "minMaxQuoteVolume": 10000000000
  },
  "rerankWeights": {
    "priceShape": 0.3,
    "candleShape": 0.3,
    "wick": 0.2,
    "volumePattern": 0.15,
    "volatility": 0.05
  }
}
```

`MULTI_SCALE` 예시:

```json
{
  "searchProfile": "multi_scale",
  "interval": "1h",
  "queryRawWindowSize": 40,
  "embeddingResolution": 48,
  "candidateRawWindowSizes": [48, 96, 192, 384],
  "distanceMetric": "l2",
  "topK": 1500,
  "filters": {
    "minMaxQuoteVolume": 10000000000
  },
  "rerankWeights": {
    "priceShape": 0.3,
    "candleShape": 0.25,
    "wick": 0.15,
    "relativeTurningPoint": 0.15,
    "timeScalePenalty": 0.1,
    "volumePattern": 0.05
  }
}
```

검색 로직은 자연어를 직접 처리하지 않는다. 항상 변환된 `SearchOption` 기준으로 동작한다.

## 11. 2차 Reranking

1차 후보의 원본 OHLCV를 조회해서 정밀 비교한다.

reranking 요소:

```text
가격 개형 유사도
양봉/음봉 흐름
몸통 비율
윗꼬리/아랫꼬리 비율
긴 꼬리 발생 위치
변동성
거래량 spike 위치
거래량 증가/감소 추세
```

거래량은 이 단계에서 반영한다.

`MULTI_SCALE` profile의 reranking은 시간축 비율을 추가로 고려한다.

```text
candidate_raw_window_size / query_raw_window_size
주요 turning point의 상대 위치
긴 꼬리/급등락 이벤트의 상대 위치
과도한 압축/확대에 대한 penalty
```

## 12. 응답 필드

검색엔진 서버 응답은 profile이 달라도 같은 top-level 구조를 사용한다. profile별로 필요한 값은 `query`, `results[].window`, `results[].scores` 안에 분리해서 담는다.

### Top-level 필드

```text
status
requestId
searchProfile
querySource
query
searchOptions
warnings
missingFields
results
```

필드 값:

```text
status:
  ok
  needs_clarification
  invalid_request
  not_found
  failed

searchProfile:
  fixed_window
  multi_scale

querySource:
  db_ohlcv
  db_ohlcv_with_image_tail
  image_extracted
```

`missingFields`는 `needs_clarification`일 때만 사용한다.

```text
missingFields:
  symbol
  interval
  date_range
```

`warnings[].code`는 아래 값을 우선 사용한다.

```text
low_image_quality
missing_chart_metadata
db_ohlcv_not_found
db_ohlcv_partial_coverage
db_ohlcv_recent_lag
image_tail_patched
image_tail_patch_failed
image_extracted_fallback
unsupported_symbol
partial_date_range
low_candidate_count
```

### query 필드

```text
symbol
interval
rangeStart
rangeEnd
detectedCandleCount
searchProfile
windowSize              # fixed_window에서 사용
queryRawWindowSize      # multi_scale에서 사용
embeddingResolution     # multi_scale에서 사용
distanceMetric
featureVersion
```

필드 값:

```text
interval:
  1h
  4h
  1d
  3d
  1w

distanceMetric:
  l2
  cosine
```

### results[] 필드

```text
rank
symbol
interval
startTime
endTime
window
distance
score
scores
metadata
chartDataRef
explanation
```

`window`는 profile별 window 정보를 담는다.

```text
window.searchProfile:
  fixed_window
  multi_scale

window.windowSize:
  fixed_window에서 사용

window.rawWindowSize:
  multi_scale에서 사용

window.embeddingResolution:
  multi_scale에서 사용

window.timeScaleRatio:
  multi_scale에서 사용
```

`scores`는 reranking 세부 점수다. 값 범위는 `0.0 ~ 1.0`을 기본으로 하고, 클수록 더 유사하다. `timeScalePenalty`는 penalty 성격이므로 클수록 감점이 크다.

```text
scores.total
scores.priceShape
scores.candleShape
scores.wick
scores.volatility
scores.volumePattern
scores.relativeTurningPoint      # multi_scale에서 사용
scores.timeScalePenalty          # multi_scale에서 사용
```

`metadata`는 filter와 표시 보조에 필요한 요약값을 담는다.

```text
metadata.marketType
metadata.priceChangePct
metadata.volatility
metadata.avgQuoteVolume
metadata.maxQuoteVolume
metadata.totalQuoteVolume
metadata.volumeSpikeRatio
metadata.volumeTrendSlope
metadata.featureVersion
```

`chartDataRef`는 Spring API가 원본 OHLCV 또는 차트 복원 데이터를 조회할 수 있게 하는 참조값이다. 검색엔진 서버가 응답에 원본 candle 전체를 항상 싣지는 않는다.

### 응답 예시

```json
{
  "status": "ok",
  "requestId": "req_123",
  "searchProfile": "multi_scale",
  "querySource": "db_ohlcv",
  "query": {
    "symbol": "BTCUSDT",
    "interval": "1h",
    "rangeStart": "2026-01-01T00:00:00Z",
    "rangeEnd": "2026-01-02T16:00:00Z",
    "detectedCandleCount": 40,
    "searchProfile": "multi_scale",
    "queryRawWindowSize": 40,
    "embeddingResolution": 48,
    "distanceMetric": "l2",
    "featureVersion": "embedding_v1"
  },
  "warnings": [],
  "missingFields": [],
  "results": [
    {
      "rank": 1,
      "symbol": "ETHUSDT",
      "interval": "1h",
      "startTime": "2024-03-01T00:00:00Z",
      "endTime": "2024-03-09T00:00:00Z",
      "window": {
        "searchProfile": "multi_scale",
        "rawWindowSize": 192,
        "embeddingResolution": 48,
        "timeScaleRatio": 4.8
      },
      "distance": 0.184,
      "score": 0.87,
      "scores": {
        "total": 0.87,
        "priceShape": 0.91,
        "candleShape": 0.84,
        "wick": 0.78,
        "volatility": 0.66,
        "volumePattern": 0.52,
        "relativeTurningPoint": 0.88,
        "timeScalePenalty": 0.12
      },
      "metadata": {
        "marketType": "crypto",
        "priceChangePct": 12.4,
        "volatility": 0.038,
        "avgQuoteVolume": 18000000000,
        "maxQuoteVolume": 44000000000,
        "totalQuoteVolume": 3450000000000,
        "volumeSpikeRatio": 2.7,
        "volumeTrendSlope": 0.18,
        "featureVersion": "embedding_v1"
      },
      "chartDataRef": "ohlcv:ETHUSDT:1h:2024-03-01T00:00:00Z:2024-03-09T00:00:00Z",
      "explanation": "Price shape and relative turning points are similar after time-scale normalization."
    }
  ]
}
```

## 13. 최종 파이프라인

```text
사용자 이미지 + 자연어/설정 입력
-> 이미지에서 symbol/interval/기간 메타정보 추출
-> 필수 메타정보가 없으면 needs_clarification 반환
-> DB에서 query 구간 원본 OHLCV 조회
-> 최근 1~2봉만 누락된 경우 이미지 기반 tail 구조를 DB feature 뒤에 붙여 보강
-> DB 데이터가 없으면 이미지 기반 캔들 수/몸통/꼬리/방향 추출로 fallback
-> SearchOption의 searchProfile 결정
-> FIXED_WINDOW: 인식/조회된 캔들 수를 12/24/48/96 중 하나로 매핑
-> MULTI_SCALE: raw_window_size와 embedding_resolution을 분리해 query embedding 생성
-> log price 변환
-> min-max 정규화
-> query embedding 생성
-> SearchOption 생성
-> searchProfile에 맞는 pgvector/HNSW index로 1차 후보 검색
-> metadata filter 적용
-> 후보 원본 OHLCV 조회
-> reranking
-> 최종 Top N 반환
```

## 14. 추후 결정 사항

```text
typical price 사용 여부
이미지 메타정보 OCR/인식 방식
DB 조회 실패 시 image_extracted fallback 품질 기준
IVFFlat 비교 실험 필요 여부
cosine 거리 비교 실험
topK 값
reranking score 공식
거래량 filter 기준값
MULTI_SCALE raw_window_size 후보 목록
MULTI_SCALE embedding_resolution 목록
FIXED_WINDOW와 MULTI_SCALE 결과 병합/표시 방식
chartDataRef 형식
```
