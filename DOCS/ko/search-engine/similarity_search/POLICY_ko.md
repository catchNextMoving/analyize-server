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

위 순서의 V1 기본 가중치는 `0.30 / 0.30 / 0.20 / 0.15 / 0.05`, V2 기본 가중치는 `0.65 / 0.15 / 0.10 / 0.05 / 0.05`다. 0을 포함해 호출자가 명시한 필드는 그대로 보존한다. V2는 bounded 가격 개형 정렬을 사용하고 나머지 채널을 보조 근거로 반영하며, 같은 listing·interval 결과가 짧은 window의 절반을 넘게 겹치면 결정적으로 억제한다.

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
