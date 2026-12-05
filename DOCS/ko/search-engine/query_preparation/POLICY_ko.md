# 검색 입력 준비 정책

[문서 안내](../INDEX_ko.md) · [전체 처리 흐름](../PIPELINE_ko.md)

## Query Source Resolution

자산군이 비어 있거나 미상이어도 바이낸스 거래소가 명시되거나 지원하는 스테이블코인 호가 통화(USDT, USDC, FDUSD, BUSD)로 끝나는 거래쌍이면 요청의 상품 유형이나 현물·파생 분류를 원본 시장 선택에 적용한다. 명시한 비가상자산 자산군은 해당 분류를 유지한다.

metadata가 충분하면 DB 원본 OHLCV를 먼저 조회한다. 조회에는 catalog에서 확정한 `symbol + exchange + market_type`이 모두 필요하며 symbol-only 우선순위로 다른 시장을 대체하지 않는다.

가상자산 원본의 상품 유형이나 현물·파생 분류를 식별하면 그 조건으로 원본 종목을 조회한다. 후보 시장 필터는 별도로 적용하며 체크포인트에는 실제로 선택한 원본 시장을 기록한다. 원본 분류가 없고 서로 다른 후보 시장이 한 종류일 때는 기존처럼 힌트로 사용한다. 후보 시장을 여러 개 지정한 순서는 원본 선택에 영향을 주지 않는다.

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

DB 구간은 보존하고 실제 누락된 봉 수만큼만 보충한다. 이미지 추출은 144봉까지 원래 봉 수를 사용한다. 더 긴 구간은 검출한 배치의 봉 수가 요청과 일치하고 92% 이상을 실측한 경우 원래 해상도로 보존한다. 나머지는 144점 이미지를 DB 시간축에 맞춰 보간한다. 누락 직전 이미지 점을 마지막 DB 종가에 고정한다. 겹치는 종가가 3개 이상이고 양의 상관과 결정계수 0.8 이상이면 그 구간에서 구한 기울기로 누락 봉의 움직임을 DB 로그 가격으로 변환한다. 나머지는 DB와 이미지의 가격 범위 비율을 적용하며, 범위가 평평하면 접합 가격을 유지한다. 몸통·꼬리와 관측된 거래량 비율은 이미지 보충 구간에서 가져온다.

DB 입력은 요청한 주기의 시작 시각이 연속이어야 한다. 중간 봉이 비면 부분 커버리지 경고와 함께 전체 이미지 형상으로 검색하며, 쓸 수 있는 이미지가 없으면 재첨부를 요청한다. 단계별 검색에서 입력 준비 이후 중간 봉이 누락되면 저장된 feature로 순위를 계산하고 불연속 원시 캔들은 사용하지 않는다.

확정한 projection은 prepared query에 저장한다. 순수 DB와 hybrid의 DB 구간은 실제 OHLC의 절대 꼬리 확장을 사용한다. 보이는 몸통 가격 범위가 평평하면 전부 `0.5`인 선을 반환하지 않고 전체 OHLC high/low 범위를 정규화 span으로 사용한다. 이미지 꼬리 비율만으로 전역 최고·최저점을 만들지 않는다. 전체 image fallback은 측정한 이미지 좌표의 표시값이 있으면 사용하고, 없으면 종가 채널을 사용한다. hybrid image tail은 접합한 종가를 유지한다. `extractionConfidence`도 이 단계에서 확정한다. 순수 DB는 `1.0`, hybrid는 DB candle 수와 image tail 품질의 가중값, image fallback은 image shape 품질을 사용한다.

이 보강은 거래소 API 즉시 호출로 처리하지 않는다. 요청량이 커지면 외부 API rate limit과 비용 문제가 커지기 때문이다. 거래소 API 기반 backfill은 별도 배치/수집 계층에서 다루고, 검색엔진 요청 경로에서는 이미지 기반 꼬리 보강을 우선한다.

반대로 테스트 DB처럼 5~6월 전체가 비어 있는 경우는 단순 최근 지연이 아니므로 DB source로 사용하지 않고 전체 image fallback으로 내려간다.


이미지만으로 검색할 때 실제 봉 수와 임베딩 표본 수가 다르면, 관측한 전체 종가의 범위로 종가 채널을 정규화한 뒤 선형 재표본화한다. 모든 봉을 규칙적인 간격에서 식별했고 해석 단계에서 확정한 봉 수와 일치하며 봉 중심 간격이 3픽셀 이상일 때 적용한다. 최종 특징 벡터는 선택된 임베딩 크기를 사용한다.

## 표시용 패턴 투영

`input_pattern.points`는 검색과 동일한 query source에서 만든 프론트 표시용 데이터다. 순수 DB source는 authoritative OHLCV의 log close를 resample하고, 꼬리의 절대 log-price 확장이 보이는 몸통 가격 범위에서 충분히 클 때만 표시 선에 포함한다. 몸통 가격 범위가 0이면 실제 꼬리가 모두 `0.5`로 사라지지 않도록 전체 OHLC high/low 범위를 정규화 span으로 사용한다. 여러 원본 candle이 같은 표시 bin으로 축소되면 순회 순서가 아니라 정규화한 절대 확장이 가장 큰 꼬리를 선택한다. Hybrid source는 DB가 담당하는 앞 구간에 authoritative 정책을 적용하고 image tail은 접합한 종가를 유지한다. 전체 image fallback에서 규칙적인 candle sequence가 제공하는 실측 표시값은 4개 검색 채널과 별도로 전달한다. 꼬리 확장이 검출한 panel 높이의 5% 이상일 때만 실제 y 좌표를 표시값으로 사용한다. 표시값은 선형 재표본화와 min-max 정규화만 수행하며 임의의 위·아래 여백이나 극값을 만들지 않는다. 실측 표시 좌표가 없는 전략은 종가 채널을 그대로 표시한다. 꼬리 비율이 크다는 사실만으로 꼬리의 가격 위치를 결정할 수 없다. 표시 전용 값은 검색 vector에 들어가지 않으며 checkpoint schema도 바꾸지 않는다.

[영문 문서](../../../eng/search-engine/query_preparation/POLICY.md)

이미지 단독 검색에서 모든 봉을 실측하고 품질 기준을 통과하면 시가·고가·저가·종가도 보존한다. 12~512개 봉에서 중심 간격이 3픽셀 이상이고 전체 고저 범위가 32픽셀 이상이어야 한다. 화면의 세로 방향을 뒤집고 네 곡선을 함께 정규화한다. 실측 봉 수는 해석 단계에서 정한 봉 수와 일치해야 하며 두 값이 같은 픽셀 관측에서 나올 수 있다.

일부 봉을 읽지 못한 경우 실측 OHLC만 모은 배열에 각 봉의 시간 위치를 나타내는 마스크를 붙일 수 있다. 양 끝에서는 각각 최대 세 칸까지 미관측 위치를 제외한다. 자르기 전부터 85% 이상, 최소 16개의 봉을 관측해야 하며 시간축을 여덟 구간으로 나눴을 때 각 구간에 하나 이상의 관측값이 있어야 한다. 가는 도지를 복원할 때는 독립된 몸통과 위아래에 붙은 중앙 꼬리를 확인한다. 끝내 읽지 못한 내부 봉은 빈 위치로 보존한다.
