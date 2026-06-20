# Analyze 서버 인수인계

## 현재 커밋

```text
5737211 feat: 검색엔진 이미지 메타데이터와 tail 보강 구현
```

이 커밋 직후 working tree는 깨끗한 상태였다.

## 이번 세션에서 완료한 작업

feature vector 데이터가 아직 DB에 전부 채워지지 않은 상태에서도 검색엔진 서버의 MVP `FIXED_WINDOW` 파이프라인을 검증할 수 있도록 기반 로직을 구현했다.

완료한 범위:

- OpenAI 이미지 메타데이터 추출 backend
- OpenAI metadata smoke test script
- timezone 기반 visible date range parsing
- 이미지 x축 tick 기반 날짜 구간 추정 허용
- DB OHLCV coverage 판단 정책
- 최근 DB tail 누락 감지
- 이미지 기반 최근 tail 보강
- OpenCV 기반 이미지 chart shape 추출 MVP
- query source별 reranking weight 처리
- CORE/PIPELINE 문서 갱신
- DB partial coverage, recent tail patch 성공, recent tail patch 실패 테스트

검증:

```text
.venv\Scripts\python.exe -m pytest
26 passed
```

로컬 OpenCV 설치 상태:

```text
opencv-python-headless: 4.13.0
numpy: 2.4.6
```

`testImg/testImg1.jpg` 이미지 추출 확인 결과:

```text
points: 48
quality: 1.0
warnings: []
```

## 주요 환경변수

```text
METADATA_EXTRACTOR_BACKEND=openai
OPENAI_API_KEY=...
OPENAI_METADATA_MODEL=...
OPENAI_REQUEST_TIMEOUT_SECONDS=20
OPENAI_METADATA_TIMEZONE=Asia/Seoul

SEARCH_REPOSITORY_BACKEND=auto
DATABASE_URL=...

DB_MIN_COVERAGE_RATIO=0.8
DB_ALLOWED_RECENT_MISSING_INTERVALS=2
DB_START_TOLERANCE_INTERVALS=2
```

`METADATA_EXTRACTOR_BACKEND` 의미:

- `heuristic`: request field, filename, prompt text 기반 로컬 추론만 사용
- `openai`: 이미지 bytes를 OpenAI API로 보내고 structured metadata를 파싱

OpenAI metadata model 관련:

- 사용자는 metadata 추출에는 굳이 큰 모델이 아니라 비용이 낮은 vision-capable model을 써도 된다고 보고 있다.
- 현재 코드는 `OPENAI_METADATA_MODEL` 값을 그대로 사용한다.
- 코드에 모델명을 hard-code하지 않는다.

## Query Source 정책

현재 query source 결정 정책은 아래와 같다.

```text
1. 필수 메타데이터 누락
   -> needs_clarification

2. DB가 요청 구간을 충분히 커버함
   -> query_source = db_ohlcv

3. DB coverage는 충분하지만 최신 1~2 interval만 누락됨
   -> warning = db_ohlcv_recent_lag
   -> 이미지에서 누락 tail candle 구조 추출
   -> query_source = db_ohlcv_with_image_tail
   -> warning = image_tail_patched

4. 최근 tail patch 실패
   -> query_source = db_ohlcv_with_image_tail
   -> status = not_found
   -> warning = image_tail_patch_failed
   -> 전체 image_extracted fallback으로 우회하지 않음

5. DB coverage가 낮거나 과거/중간/긴 tail 구간이 크게 비어 있음
   -> warning = db_ohlcv_partial_coverage
   -> 전체 image_extracted fallback 시도

6. DB candle이 아예 없음
   -> warning = db_ohlcv_not_found
   -> 전체 image_extracted fallback 시도
```

중요한 사용자 결정:

요청 경로에서 거래소 API를 즉시 호출해서 최근 누락 OHLCV를 보강하지 않는다. 사용자는 요청량이 많아지면 rate limit과 비용 문제가 생긴다는 이유로 이 방식을 거부했다. 검색엔진 요청 경로에서는 이미지 기반 tail 보강을 우선한다. 거래소 API 기반 backfill은 별도 수집/배치 계층의 책임이다.

## OpenCV 이미지 추출 상태

현재 구현은 MVP 1차 구현이다. 운영 완성급은 아니다.

구현 위치:

```text
app/features/chart_image.py
```

현재 동작:

- 모바일 다크 차트와 유사한 영역을 crop
- 초록/빨강 candle pixel 감지
- target window bin으로 차트 영역 분할
- `CandleFeaturePoint` 생성
- 빈 bin은 주변 point로 보간
- contour 기반 candle 분리는 보조 fallback으로 유지

출력 feature point:

```text
price_level
signed_body_ratio
upper_wick_ratio
lower_wick_ratio
volume_ratio
```

현재 `price_level` 기준:

```text
양봉 -> body top을 close 위치로 사용
음봉 -> body bottom을 close 위치로 사용
```

즉 현재 price level은 종가 위치 기반의 normalized image structure다. 실제 OHLC 가격이 아니다.

사용자가 물어본 대안:

```text
양봉 -> high
음봉 -> low
```

이 방식도 구현은 쉽다. 다만 이미지 query만 이 기준으로 바꾸면 DB feature와 의미가 달라진다. DB feature 생성 정책도 같은 기준으로 맞춰야 한다.

나중에 실험하려면 아래처럼 설정값을 두는 방식이 좋다.

```text
PRICE_LEVEL_MODE=close | directional_extreme
```

명시 요청이 있거나 DB feature 생성 정책을 같이 바꾸기 전에는 현재 `close` 기준을 유지한다.

## OpenAI Metadata Smoke Test

스크립트 위치:

```text
scripts/openai_metadata_smoke.py
```

실행:

```powershell
.venv\Scripts\python.exe scripts\openai_metadata_smoke.py testImg\testImg1.jpg
```

`METADATA_EXTRACTOR_BACKEND=openai`, `OPENAI_API_KEY`가 설정되어 있으면 이미지를 OpenAI API로 전송한다.

이전 세션에서 사용자는 `testImg/testImg1.jpg`를 OpenAI API로 전송해 metadata 추출 테스트를 해도 된다고 승인했다. 새 세션에서 다시 실행할 때는 tool policy상 필요하면 다시 확인한다.

`testImg1`에서 관찰된 최신 metadata:

```text
symbol: GUAUSDT
exchange: Binance
interval: 1d
date_range: 대략 2026-04-12 09:00 ~ 2026-06-20 09:00 Asia/Seoul
date_range_is_inferred: true
visible_time_ticks: 2026-04-12 09:00, 2026-05-10 09:00, 2026-06-07 09:00 포함
```

## 로컬 DB에서 관찰한 상태

현재 DB에서 `GUAUSDT 1d` 데이터는 4월까지만 존재했다.

```text
min open_time: 2025-12-21T09:00:00+09:00
max open_time: 2026-04-30T09:00:00+09:00
count: 131
market_type: USD_M_FUTURES
```

이미지에서 추정된 범위가 6월까지라면, 이건 최신 1~2봉 누락이 아니라 5~6월 전체가 비어 있는 큰 tail 누락이다.

따라서 현재 로컬 DB 기준 예상 동작:

```text
db_ohlcv_recent_lag 아님
db_ohlcv_partial_coverage
image_extracted fallback
```

## 다음 추천 작업

다음 세션에서는 실제 endpoint end-to-end 테스트부터 진행하는 것이 좋다.

### 1. `testImg/testImg1.jpg`로 `/api/v1/searches` 테스트

목표:

```text
multipart image request
-> OpenAI metadata extraction
-> DB OHLCV lookup
-> DB coverage 판단
-> image_extracted fallback 또는 db_ohlcv_with_image_tail
-> candidate search response
```

현재 로컬 DB 기준 예상:

```text
OpenAI가 GUAUSDT / 1d / inferred date range 추출
DB는 4월 데이터까지만 반환
coverage가 최근 1~2봉 누락 수준이 아님
server는 image_extracted fallback 사용
feature table이 아직 없으면 candidate search 단계에서 not_found 반환 가능
```

feature vector가 아직 없어도 pipeline은 후보 검색 직전까지 검증 가능하다.

feature table이 없다면 정상 structured response는 아래처럼 나와야 한다.

```text
status = not_found
warning = feature_table_not_found
```

### 2. Spring/main server와 응답 계약 확인

아래 응답을 main server가 어떻게 처리할지 문서화하거나 확인한다.

```text
needs_clarification
not_found + feature_table_not_found
not_found + image_tail_patch_failed
image_extracted fallback warnings
db_ohlcv_with_image_tail source
```

단, main server 구현 작업 자체를 여기서 하라는 뜻은 아니다. 검색엔진 서버의 응답 계약을 정리하는 목적이다.

### 3. feature table 생성 후 pgvector 조회 검증

메인/수집 쪽에서 feature vector 생성이 끝나면 검색엔진 서버에서 아래 테이블 조회를 실제 검증한다.

```text
chart_window_feature_fixed_12
chart_window_feature_fixed_24
chart_window_feature_fixed_48
chart_window_feature_fixed_96
```

확인할 것:

```text
dimension match
interval filter
metadata filter
topK
distance ordering
```

### 4. OpenCV 추출 품질 고도화

현재는 `testImg1`에서는 동작하지만 운영용으로는 추가 고도화가 필요하다.

필요한 작업:

```text
chart 영역 자동 탐지
지표선/오버레이 제거
테마별 색상 threshold
light theme 대응
흑백 candle 대응
volume 영역 추출 여부 결정
fixture 이미지 추가
추출 debug 이미지 저장
```

### 5. API 계약 문서 추가

추천 문서:

```text
DOCS/ko/search-engine/API_CONTRACT_ko.md
DOCS/eng/search-engine/API_CONTRACT.md
```

포함할 내용:

```text
POST /api/v1/searches multipart request
POST /api/v1/analysis/search JSON request
SearchOption fields
query_source values
warning code handling
example responses
feature table missing behavior
```

## 유용한 명령어

테스트:

```powershell
.venv\Scripts\python.exe -m pytest
```

OpenAI metadata smoke test:

```powershell
.venv\Scripts\python.exe scripts\openai_metadata_smoke.py testImg\testImg1.jpg
```

OpenCV 추출 quick check:

```powershell
.venv\Scripts\python.exe -c "from pathlib import Path; from app.features.chart_image import ImageShapeExtractor, ExtractedChartMetadata; from app.domain.enums import CandleInterval; from app.schemas.analysis import DateRange; from datetime import datetime, timezone; data=Path('testImg/testImg1.jpg').read_bytes(); meta=ExtractedChartMetadata(symbol='GUAUSDT', interval=CandleInterval.ONE_DAY, date_range=DateRange(start_time=datetime(2026,4,12,9,tzinfo=timezone.utc), end_time=datetime(2026,6,20,9,tzinfo=timezone.utc)), warnings=[]); r=ImageShapeExtractor().extract_shape_points(meta, data, 48); print({'points': len(r.points), 'quality': r.quality.quality_score, 'warnings': [(w.code.value, w.message) for w in r.warnings]})"
```

## 협업 메모

사용자는 검색엔진 서버에서 해야 할 작업만 직접적으로 진행하길 원한다. main server 작업을 나열하지 말고, 필요할 때만 검색엔진 서버의 integration contract 관점에서 언급한다.

사용자는 추상적인 계획보다 실제 구현, 검증, 다음 명령 단위의 구체적인 진행을 선호한다.

커밋 메시지 스타일:

```text
feat: 한글 설명
fix: 한글 설명
docs: 한글 설명
```

영어 conventional prefix를 붙이고, subject body는 한글로 작성한다.
