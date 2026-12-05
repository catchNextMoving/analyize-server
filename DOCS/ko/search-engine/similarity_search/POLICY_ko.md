# 후보 검색과 재정렬 정책

[문서 안내](../INDEX_ko.md) · [전체 처리 흐름](../PIPELINE_ko.md)

## 1차 후보 검색

후보 시작일이 없는 DB 기반 V2 검색은 원본 이력과 미확인 점수 상한이 조회 예산에 들어오면 모든 적격 구간을 기준으로 상위 결과를 검증한다. 통합 API와 단계형 API는 같은 점수, 동점 순서, 겹침 및 후보 자격 규칙을 사용한다. 더 넓은 검색에서는 근사 결과가 반환될 수 있다.

[feature table 선택과 조회 구현](code/RETRIEVAL_ko.md)

feature table이 아직 없으면 서버는 실패로 터뜨리지 않고 `not_found`와 `feature_table_not_found` warning을 반환한다.

V1 feature row는 결정적인 ranking page 단위로 조회한다. 정확히 `window_size`개의 연속된 DB candle을 가진 후보만 `top_k * 10` 유효 후보 목표값에 포함한다. 불완전한 window를 제외하면 목표값을 채우거나 ranking feature row가 소진될 때까지 다음 page를 계속 조회한다.

V2는 가격 sidecar와 4채널 fixed feature 인덱스를 각각 조회한다. 두 조회 모두 양쪽 테이블에 대응하는 행이 있는 구간을 대상으로 한다. Sidecar schema가 없거나 호환되지 않으면 명시적인 `candidate_search_failed` 준비 상태 오류를 반환하며 V2 요청을 V1으로 자동 fallback하지 않는다.

후보 점수 계산 중 요청 제한 시간이 지나면 통합·단계형 검색 모두 `failed` 상태와 `ranking_failed` 경고를 반환한다. 진단 로그에는 재순위 계산 단계와 `deadline_exhausted` 원인을 기록한다.

가격 모양을 우선하는 V2 검색은 원본 가격 곡선을 비교해 후보를 보충할 수 있다. DB 캔들에는 시가·고가·저가·종가를, 이미지에서 규칙적인 봉 전체를 실측한 경우 한 세로축에서 읽은 시가·고가·저가·종가를 사용한다. 그 밖의 이미지 특징에는 추출된 종가 곡선을 사용한다. 최종 순위는 요청 가중치와 겹침 제거 정책을 따른다.

V2 이미지의 일부 봉이 가려진 경우 실측 OHLC의 시간 위치를 보존한다. 후보를 같은 위치에서 비교하고 여덟 시간 구간의 고저 범위와 몸통·꼬리 비율도 비교한다. 검색 구간의 모든 봉에서 OHLC를 실측한 이미지에는 가격 형태 점수의 절반에 OHLC 궤적·고저 범위·전환점 비교를 적용한다. 정규화한 궤적은 96개 위치에서 비교하고 고저 범위는 여덟 시간 구간의 원본 고가·저가로 비교하므로 표본 위치 사이의 짧은 꼬리도 점수에 반영된다. 범위가 넓은 검색은 적격 후보 중 일부만 채점할 수 있다.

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

1차 후보 검색은 피처 테이블의 메타데이터로 거래량·거래대금 필터를 적용한다. `quote_volume`의 단위는 해당 시장의 호가 자산이다. V2는 시간에 따른 거래대금 분포를 후보 선별과 최종 `volume_pattern` 점수에 반영한다.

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

위 순서의 V1 기본 가중치는 `0.30 / 0.30 / 0.20 / 0.15 / 0.05`, V2 기본 가중치는 `0.82 / 0.07 / 0.07 / 0.02 / 0.02`다. 0을 포함해 호출자가 명시한 필드는 그대로 보존한다. V2는 bounded 가격 개형 정렬을 사용하고 나머지 채널을 보조 근거로 반영한다. 최종 점수 계산 후 같은 거래소·기초 코인 쌍·interval의 구간이 짧은 window의 절반을 넘게 겹치면 현물·선물을 함께 비교해 유사도가 가장 높은 하나만 남긴다. 같은 코인의 별개 과거 구간은 유지한다. 바이낸스 BONK, FLOKI, LUNC, PEPE, SHIB, XEC의 1000단위 USDT 무기한 선물은 원본 구간 제외와 중복 결과 판정에서 같은 기초자산의 현물과 연결한다. [바이낸스 선물 지수 구성 정보](https://fapi.binance.com/fapi/v1/constituents?symbol=1000BONKUSDT)에 명시된 현물 종목을 기준으로 하며 그 밖의 종목은 숫자 접두사를 유지한다.

V2는 입력 차트와 같은 거래소·기초 코인 쌍·interval에서 원본 기간과 조금이라도 겹치는 후보를 현물·선물 구분 없이 제외한다. 통합·progressive 양쪽에서 저장된 원본 식별 정보와 날짜 범위로 내부 조건을 만들고 SQL lane limit 전 및 시작점 보정 후에 적용한다. 날짜 범위를 아는 DB·이미지 tail·이미지 추출 입력에 적용하며 식별 정보나 기간이 없으면 원본 제외를 보장할 수 없다. 공개 effective options와 hash 계약은 유지한다.

### 원래 길이를 사용하는 V2 정렬

V2 DTW는 각 feature의 가격 채널 전체를 사용한다. 현재 지원하는 모든 window(`12, 24, 48, 72, 96, 120, 144`)와 이들 사이의 모든 길이 조합에서 원래 sample을 비교하며, 고정 96 point 중간 표현을 만들지 않는다. 예를 들어 72 point 입력과 120 point 후보는 120×72 직사각형 격자에서 비교한다. 1차 후보 검색의 길이별 vector와 table은 유지한다.

시작·끝과 시간 순서는 고정한다. 시간축 허용 band는 두 길이의 비율에 맞춘 대각선을 따른다. 짧은 시계열 기준 반경은 `floor((min(n, m) - 1) * band_fraction)`이고, 길이가 다를 때 필요한 이산 계단 경로가 연결되도록 최소 반 칸을 허용한다. 기본값 `0.1`에서 같은 길이 48 point와 72 point의 허용 반경은 각각 4칸과 7칸이다. band 밖의 대응은 허용하지 않으며 가격이나 전환 순서를 바꾸지 않는다.

추가 가로·세로 이동마다 `warp_penalty`를 더한다. 서로 다른 길이에는 `abs(n - m)`번의 이동이 필수이므로 그 기본 벌점은 제거하고, 누적 비용을 `max(n, m)`으로 나눈 뒤 제곱근을 취한다. 따라서 같은 flat 가격은 길이가 달라도 거리 0으로 일치하고, 일정한 가격 차이는 같은 RMS 척도를 유지한다. 두 행만 보관하므로 메모리는 짧은 시계열 길이에 비례하고, 최악의 연산량은 두 길이의 곱에 비례한다.

V2 가격 유사도는 제한된 DTW 20%, 같은 시점의 종가 RMS 10%, 네 가격의 공통 축 OHLC RMS 60%, 12점 구간별 부호 있는 변화량 10%로 계산한다. 각 차트의 로그 저가·고가 범위로 시가·고가·저가·종가를 함께 정규화한다. 이미지와 이미지 tail 입력에서는 OHLC 몫을 종가 RMS에 더한다. DTW 이외의 비교는 짧은 시계열을 긴 쪽 길이로 보간한다. 변화 폭이 작은 구간에서는 방향이 달라도 감점이 작다. V2 후보 로딩에서는 종료 시각이 시작 시각 이하인 캔들을 제외하고 불완전한 후보 구간을 버린다.

`db_ohlcv` query source:

```text
price_shape + candle_shape + wick + volume_pattern + volatility
```

V2 DB 검색에서 거래대금 점수는 로그 거래대금을 각 구간 안에서 정규화해 얻은 유사도에서 시작한다. 전체 거래대금 중 해당 시점까지 거래된 비중을 같은 간격의 경계 65곳에서 비교하고 두 누적 곡선 사이 면적의 0.45배를 뺀다. 가격·몸통·꼬리에도 가중치가 있으면 64곳의 정규화 시고저종 차이를 두 구간의 평균 거래대금 비중으로 가중한다. 이 차이에 곱하는 계수는 0.25에 ‘가격·몸통·꼬리 가중치 합을 거래대금 가중치로 나눈 값’과 1 중 작은 값을 곱한 값이다. 점수 하한은 0이다. 거래대금이 모두 0인 구간과 실제 거래가 있는 구간의 거래대금 점수는 0이다. 거래대금이 누락된 구간은 기존 가중치 정규화 규칙에 따라 해당 항목을 제외한다.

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
