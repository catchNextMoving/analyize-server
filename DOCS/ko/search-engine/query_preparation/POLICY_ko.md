# 검색 입력 준비 정책

[문서 안내](../INDEX_ko.md) · [전체 처리 흐름](../PIPELINE_ko.md)

## Query Source Resolution

metadata가 충분하면 DB 원본 OHLCV를 먼저 조회한다. 조회에는 catalog에서 확정한 `symbol + exchange + market_type`이 모두 필요하며 symbol-only 우선순위로 다른 시장을 대체하지 않는다.

```text
symbol + exchange + market_type + interval + visible_start_time + visible_end_time
-> MarketDataRepository.get_candles()
```

조회 결과가 있으면:

```text
query_source = db_ohlcv
query_candles = DB candles
```

조회 결과가 없으면:

```text
query_source = image_extracted
warning = db_ohlcv_not_found
warning = image_extracted_fallback
```

이때 OpenCV 기반 image shape extractor를 실행한다. fallback은 절대 OHLC 가격을 조작하지 않고 normalized 구조 feature를 만든다.


local OCR 후처리 또는 OpenCV shape heuristic의 예상 밖 실패는 public extraction 경계에서 안전한 고정 warning으로 변환한다. 구조화 로그에는 request ID, failure stage, exception type과 elapsed time을 기록하고 raw exception 문구는 API 응답에 넣지 않는다.
OpenCV는 optional dependency다. 설치되지 않은 환경에서는 normalized shape extractor가 고정 failure warning을 반환하고 query preparation은 `missing_fields=["image"]`와 함께 `needs_clarification`을 반환한다. 절대 OHLC image adapter는 시도하지 않는다.


## DB OHLCV Coverage Policy

DB 조회 결과가 일부라도 있다고 무조건 `db_ohlcv` source로 사용하지 않는다. 요청 구간 대비 DB candle coverage를 검사한다.

환경값:

```text
DB_MIN_COVERAGE_RATIO=0.7
DB_START_TOLERANCE_INTERVALS=2
```

정책:

```text
DB coverage가 설정된 최소값 이상이고 마지막 tail 구간이 비어 있음
-> db_ohlcv_recent_lag warning 추가
-> OpenCV image shape extractor로 누락 꼬리 candle 구조 추출
-> DB candle feature point 뒤에 image tail point를 붙여 query embedding 생성
-> query_source = db_ohlcv_with_image_tail
-> image_tail_patched warning 추가

tail 보강이 실패함
-> image_tail_patch_failed warning
-> query_source = db_ohlcv_with_image_tail
-> not_found 반환
-> 전체 image_extracted fallback으로 우회하지 않음

DB coverage가 설정된 최소값 미만이거나 시작 구간 허용 범위를 벗어남
-> db_ohlcv_partial_coverage warning
-> image_extracted fallback 시도

DB candle이 아예 없음
-> db_ohlcv_not_found warning
-> image_extracted fallback 시도
```

운영에서는 수집 지연으로 DB가 제출된 차트보다 뒤처질 수 있다. DB coverage가 설정된 최소값 이상이면 별도의 tail 길이 제한을 적용하지 않고, 사용자가 보낸 이미지에서 누락 tail 구조를 추출해 DB 기반 query feature 뒤에 붙인다.

DB 중간에 누락된 봉이 있으면 검색 벡터의 네 채널과 표시용 차트 모두 첫 봉의 시작 시각부터 경과한 봉 주기를 기준으로 계산한다. 누락 구간은 양쪽 관측값 사이에서 선형 보간하며 실제 봉의 윗꼬리와 아랫꼬리는 원래 시각에 표시한다. OHLCV 행을 새로 만들지 않는다. 시작 시각이 중복되거나 역순이거나 봉 주기에 맞지 않으면 구간 부족으로 처리해 이미지 경로를 시도한다.

마지막 DB 봉 이후의 누락 구간만 이미지로 보강한다. 예를 들어 일봉 218개 중 158번째와 218번째가 빠져도 전체 시간축은 218일로 유지한다. 이미지로는 218번째 봉만 보강하고 혼합 추출 신뢰도는 실제 DB 봉 216개와 이미지 1개를 기준으로 계산한다.

접합 과정에서는 DB에서 만든 모든 feature point를 변경하지 않고 그대로 유지한다. 누락 tail이 `N`개면 이미지 추출 결과에는 누락 구간 직전 point 1개와 누락된 `N`개 point가 있어야 한다. 직전 image point를 마지막 DB point에 맞춘 뒤, image 가격 범위를 DB 가격 범위로 scale하여 각 누락 image point가 직전 point에서 움직인 가격 차이를 보존한다. DB 뒤에는 누락된 `N`개 point만 추가한다. 따라서 DB 구간은 authoritative data로 그대로 남고 첫 누락 구간의 상승·하락과 이후 image tail 움직임도 유지된다. 두 가격 범위 중 하나가 flat이면 추가 point의 가격은 마지막 DB 가격에 고정하되 추출된 body, wick, volume ratio는 보존한다.

확정한 projection은 prepared query에 저장한다. 순수 DB와 hybrid의 DB 구간은 실제 OHLC의 절대 꼬리 확장을 사용한다. 보이는 몸통 가격 범위가 평평하면 전부 `0.5`인 선을 반환하지 않고 전체 OHLC high/low 범위를 정규화 span으로 사용한다. 이미지 꼬리 비율만으로 전역 최고·최저점을 만들지 않는다. 전체 image fallback은 측정한 이미지 좌표의 표시값이 있으면 사용하고, 없으면 종가 채널을 사용한다. hybrid image tail은 접합한 종가를 유지한다. `extractionConfidence`도 이 단계에서 확정한다. 순수 DB는 `1.0`, hybrid는 DB candle 수와 image tail 품질의 가중값, image fallback은 image shape 품질을 사용한다.

이 보강은 거래소 API 즉시 호출로 처리하지 않는다. 요청량이 커지면 외부 API rate limit과 비용 문제가 커지기 때문이다. 거래소 API 기반 backfill은 별도 배치/수집 계층에서 다루고, 검색엔진 요청 경로에서는 이미지 기반 꼬리 보강을 우선한다.

반대로 테스트 DB처럼 5~6월 전체가 비어 있는 경우는 단순 최근 지연이 아니므로 DB source로 사용하지 않고 전체 image fallback으로 내려간다.


## 표시용 패턴 투영

`input_pattern.points`는 검색과 동일한 query source에서 만든 프론트 표시용 데이터다. 순수 DB source는 authoritative OHLCV의 log close를 resample하고, 꼬리의 절대 log-price 확장이 보이는 몸통 가격 범위에서 충분히 클 때만 표시 선에 포함한다. 몸통 가격 범위가 0이면 실제 꼬리가 모두 `0.5`로 사라지지 않도록 전체 OHLC high/low 범위를 정규화 span으로 사용한다. 여러 원본 candle이 같은 표시 bin으로 축소되면 순회 순서가 아니라 정규화한 절대 확장이 가장 큰 꼬리를 선택한다. Hybrid source는 DB가 담당하는 앞 구간에 authoritative 정책을 적용하고 image tail은 접합한 종가를 유지한다. 전체 image fallback에서 규칙적인 candle sequence가 제공하는 실측 표시값은 4개 검색 채널과 별도로 전달한다. 꼬리 확장이 검출한 panel 높이의 5% 이상일 때만 실제 y 좌표를 표시값으로 사용한다. 표시값은 선형 재표본화와 min-max 정규화만 수행하며 임의의 위·아래 여백이나 극값을 만들지 않는다. 실측 표시 좌표가 없는 전략은 종가 채널을 그대로 표시한다. 꼬리 비율이 크다는 사실만으로 꼬리의 가격 위치를 결정할 수 없다. 표시 전용 값은 검색 vector에 들어가지 않으며 checkpoint schema도 바꾸지 않는다.

[영문 문서](../../../eng/search-engine/query_preparation/POLICY.md)
