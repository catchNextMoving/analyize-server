# 후보 검색과 재정렬 정책

[문서 안내](../INDEX_ko.md) · [전체 처리 흐름](../PIPELINE_ko.md)

## 1차 후보 검색

[feature table 선택과 조회 구현](code/RETRIEVAL_ko.md)

feature table이 아직 없으면 서버는 실패로 터뜨리지 않고 `not_found`와 `feature_table_not_found` warning을 반환한다.

V1 feature row는 결정적인 ranking page 단위로 조회한다. 정확히 `window_size`개의 연속된 DB candle을 가진 후보만 `top_k * 10` 유효 후보 목표값에 포함한다. 불완전한 window를 제외하면 목표값을 채우거나 ranking feature row가 소진될 때까지 다음 page를 계속 조회한다.

V2는 준비된 sidecar에서 가격 개형 후보만 조회한 뒤 변경하지 않은 V1 4채널 feature row와 조인한다. Sidecar schema가 없거나 호환되지 않으면 명시적인 `candidate_search_failed` 준비 상태 오류를 반환하며 V2 요청을 V1으로 자동 fallback하지 않는다.

현재 지원하는 metadata filter:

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

거래량/거래대금 hard filter는 feature table metadata column을 기준으로 1차 후보 검색에서 적용한다. `quote_volume`은 market quote asset 기준이다. 거래량의 시간적 모양 유사도는 2차 reranking의 `volume_pattern`에서 반영한다.

검색 범위 filter는 후보군 축소 조건으로 적용한다.

```text
symbol_mode = SAME_SYMBOL_ONLY
-> query symbol과 같은 symbol만 검색

timeframe_mode = EXACT_TIMEFRAME
-> query interval과 같은 interval만 검색

timeframe_mode = SAME_TIME_UNIT
-> query interval과 같은 시간 단위만 검색

asset_scope = SAME_ASSET_CLASS
-> query 자산군과 같은 자산군만 검색

instrument_type_scope = SAME_INSTRUMENT_TYPE
-> common_stock, spot_pair 같은 정확한 상품 유형이 동일한 후보만 검색

product_form_scope = SAME_PRODUCT_FORM
-> 현물성(cash)/파생(derivative) 상위 분류가 동일한 후보만 검색
```

선택한 scope가 요구하는 query metadata가 없으면 전체 검색으로 넓히지 않고 `needs_clarification`을 반환한다. 기본 `ANY_*` scope에서는 이 규칙을 적용하지 않는다. 자산군, 정확한 상품 유형, 현물·파생 product form은 서로 독립된 필터다.

integrated 검색과 progressive `/input-pattern`의 필수 scope 검증은 metadata, intent, catalog 해석 직후이면서 DB candle 조회와 이미지 feature 추출 전에 수행한다. 이미지·prompt·파일명·catalog가 필수 값을 채울 수 있으므로 metadata 해석은 먼저 유지한다. progressive `/results`는 저장된 scope를 feature 복원과 검색 실행 전에 검증한다.


## 2차 Reranking

후보별 원본 candle을 조회해 reranking한다.

기본 score component:

```text
price_shape
candle_shape
wick
volume_pattern
volatility
```

위 순서의 V1 기본 가중치는 `0.30 / 0.30 / 0.20 / 0.15 / 0.05`, V2 기본 가중치는 `0.50 / 0.07 / 0.07 / 0.30 / 0.06`다. 0을 포함해 호출자가 명시한 필드는 그대로 보존한다. V2는 bounded 가격 개형 정렬을 사용하고 나머지 채널을 보조 근거로 반영한다. 최종 점수 계산 후 같은 거래소·기초 코인 쌍·interval의 구간이 짧은 window의 절반을 넘게 겹치면 현물·선물을 함께 비교해 유사도가 가장 높은 하나만 남긴다. 같은 코인의 별개 과거 구간은 유지한다. Binance SHIB/1000SHIB 및 PEPE/1000PEPE는 명시적인 별칭으로 연결하며 임의의 숫자 접두사를 제거하지 않는다.

V2는 입력 차트와 같은 거래소·기초 코인 쌍·interval에서 원본 기간과 조금이라도 겹치는 후보를 현물·선물 구분 없이 제외한다. 통합·progressive 양쪽에서 저장된 원본 식별 정보와 날짜 범위로 내부 조건을 만들고 SQL lane limit 전 및 시작점 보정 후에 적용한다. 날짜 범위를 아는 DB·이미지 tail·이미지 추출 입력에 적용하며 식별 정보나 기간이 없으면 원본 제외를 보장할 수 없다. 공개 effective options와 hash 계약은 유지한다.

### 원래 길이를 사용하는 V2 정렬

V2 DTW는 각 feature의 가격 채널 전체를 사용한다. 현재 지원하는 모든 window(`12, 24, 48, 72, 96, 120, 144`)와 이들 사이의 모든 길이 조합에서 원래 sample을 비교하며, 고정 96 point 중간 표현을 만들지 않는다. 예를 들어 72 point 입력과 120 point 후보는 120×72 직사각형 격자에서 비교한다. 1차 후보 검색의 길이별 vector와 table은 유지한다.

시작·끝과 시간 순서는 고정한다. 시간축 허용 band는 두 길이의 비율에 맞춘 대각선을 따른다. 짧은 시계열 기준 반경은 `floor((min(n, m) - 1) * band_fraction)`이고, 길이가 다를 때 필요한 이산 계단 경로가 연결되도록 최소 반 칸을 허용한다. 기본값 `0.1`에서 같은 길이 48 point와 72 point의 허용 반경은 각각 4칸과 7칸이다. band 밖의 대응은 허용하지 않으며 가격이나 전환 순서를 바꾸지 않는다.

추가 가로·세로 이동마다 `warp_penalty`를 더한다. 서로 다른 길이에는 `abs(n - m)`번의 이동이 필수이므로 그 기본 벌점은 제거하고, 누적 비용을 `max(n, m)`으로 나눈 뒤 제곱근을 취한다. 따라서 같은 flat 가격은 길이가 달라도 거리 0으로 일치하고, 일정한 가격 차이는 같은 RMS 척도를 유지한다. 두 행만 보관하므로 메모리는 짧은 시계열 길이에 비례하고, 최악의 연산량은 두 길이의 곱에 비례한다.

가격 점수의 DTW/RMS/큰 방향 비중 `0.70 / 0.20 / 0.10`은 유지한다. DTW 외의 RMS, 몸통·꼬리, 거래량, 변동성 비교는 양쪽을 96점으로 줄이는 대신 짧은 시계열만 긴 쪽 길이에 맞춰 보간한다. 12점 방향 요약은 큰 추세를 보는 별도 보조 점수이며 DTW 입력이 아니다. 거래량 결측 처리, V1 동작, feature 차원, checkpoint schema는 유지한다. 이는 V2의 점수 계산 규칙이며 운영 검색 품질의 개선 여부는 별도 평가가 필요하다.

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
DB OHLCV로 만든 feature + 이미지에서 추출한 최근 꼬리 구조
price_shape + candle_shape + wick
```

이미지 fallback 또는 이미지 꼬리 보강에서는 거래량/변동성을 끝까지 신뢰할 수 없으므로 `volume_pattern`과 `volatility` weight를 0으로 둔다.

[영문 문서](../../../eng/search-engine/similarity_search/POLICY.md)
