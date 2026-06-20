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
- 자연어 검색의도 resolver MVP
- OpenAI structured search-intent resolver backend
- search-intent smoke script
- multipart endpoint smoke script
- 거래량/거래대금 hard filter 복구 및 명확화
- CORE/PIPELINE 문서 갱신
- DB partial coverage, recent tail patch 성공, recent tail patch 실패 테스트

검증:

```text
.venv\Scripts\python.exe -m pytest
45 passed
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
SEARCH_INTENT_RESOLVER_BACKEND=heuristic
OPENAI_API_KEY=...
OPENAI_METADATA_MODEL=...
OPENAI_INTENT_MODEL=...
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

`SEARCH_INTENT_RESOLVER_BACKEND` 의미:

- `heuristic`: prompt text에서 명시적인 symbol, interval, market_type, exclude_symbols, 일부 rerank weight hint만 로컬로 보완
- `openai`: prompt text를 OpenAI structured output으로 해석해 metadata 보완값, hard filter, rerank weight, unsupported condition으로 정규화

자연어 검색의도 해석 정책:

- 검색 core는 자연어를 직접 실행하지 않는다.
- 자연어는 먼저 `SearchOption`과 보완 metadata로 변환한다.
- 거래량/거래대금 하한처럼 후보를 제거해야 하는 조건은 hard filter로 보낸다.
- 거래량 모양, 꼬리, 가격 흐름, 변동성처럼 정렬 의도에 가까운 조건은 rerank weight로 보낸다.
- OpenAI 해석 confidence가 낮으면 적용하지 않고 `low_search_intent_confidence` warning을 반환한다.
- 지원하지 않는 조건은 `unsupported_search_intent` warning으로 남긴다.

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

### 1. OpenAI search-intent smoke test

목표:

```text
SEARCH_INTENT_RESOLVER_BACKEND=openai
prompt_text = 자연어 검색 요청
-> metadata_overrides / filters / rerank_weights / unsupported_conditions structured output 확인
```

확인할 대표 문장:

```text
BTC 1시간봉에서 선물만 보고 ETH는 제외, 거래량 모양도 비슷한 구간
거래대금 100억 이상 터진 구간만
마지막에 거래량이 터지면서 비슷하게 오른 구간
```

원화 금액은 현재 `quote_volume` 단위와 바로 일치하지 않으므로, 환율 변환 정책이 없으면 unsupported condition으로 보내는 것이 맞다.

### 2. `testImg/testImg1.jpg`로 `/api/v1/searches` 테스트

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

### 3. 검색 옵션/필터 계약 정합성 유지

현재 MVP 1차 후보 검색 filter:

```text
market_types
exclude_symbols
start_time_from
end_time_to
min_avg_quote_volume
min_max_quote_volume
min_total_quote_volume
min_volume_spike_ratio
```

거래량/거래대금 hard filter는 feature table metadata를 기준으로 1차 후보 검색에서 적용한다. `quote_volume`은 market quote asset 기준이며, 거래량의 시간적 모양 유사도는 2차 reranking의 `volume_pattern`에서 반영한다. `min_quote_volume`처럼 의미가 애매한 단일 필드는 허용하지 않는다.

다음 세션에서 확정할 것:

```text
프론트/메인서버가 넘길 최종 request JSON
기본 top_k 값
기본 window_size 결정 방식
market_type 값 표준
exclude_symbols 처리 방식
기간 필터의 timezone 기준
```

검색엔진 서버 관점에서는 request schema와 validation, warning/invalid_request 응답을 고정하면 된다.

### 4. Spring/main server와 응답 계약 확인

아래 응답을 main server가 어떻게 처리할지 문서화하거나 확인한다. 단, main server 구현 작업 자체를 여기서 하라는 뜻은 아니다. 검색엔진 서버의 API contract를 명확히 하는 목적이다.

```text
needs_clarification
not_found + feature_table_not_found
not_found + image_tail_patch_failed
image_extracted fallback warnings
db_ohlcv_with_image_tail source
search_intent_interpretation_failed
low_search_intent_confidence
unsupported_search_intent
```

### 5. feature table 생성 후 pgvector 조회 검증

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
top_k
distance ordering
```

### 6. 실제 DB 데이터 기준 품질 테스트

feature vector가 채워지면 실제 DB 데이터로 검색 품질을 본다.

우선 테스트할 query 후보:

```text
BTCUSDT 1h
GUAUSDT 1d
ETHUSDT 1h
```

확인할 것:

```text
top_k 결과가 구조적으로 납득 가능한지
같은 symbol만 과도하게 뜨지 않는지
volume_pattern reranking이 기대대로 순위를 조정하는지
window_size별 결과 품질 차이
interval별 결과 품질 차이
distance 상위 후보와 reranking 상위 후보가 얼마나 달라지는지
이상한 후보가 많이 뜨는 패턴
```

이 단계에서 `top_k`, reranking weight, metadata filter 기본값을 조정한다.

### 7. Reranking 고도화

현재 reranking은 MVP 형태다.

다음으로 고도화할 점:

```text
가격 shape 유사도 공식 개선
candle body 유사도 공식 개선
upper/lower wick 유사도 공식 개선
긴 꼬리 발생 위치 반영
volume pattern 점수 공식 개선
volatility 점수 공식 개선
이미지 fallback source에서 volume/volatility 제외 정책 재확인
score component별 weight 튜닝
```

목표는 단순 vector distance 후보를 그대로 쓰지 않고, 원본 OHLCV 기반 2차 비교에서 사람이 보기에도 납득 가능한 순서를 만드는 것이다.

### 8. OpenCV image extraction 고도화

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

추가로 다양한 fixture 이미지를 넣어서 아래 케이스를 비교해야 한다.

```text
거래소별 UI
모바일/데스크톱 캡처
밝은 테마
흑백 candle
차트 위 포지션/PNL 오버레이
볼린저밴드/MA 등 지표선이 강한 이미지
volume 영역이 포함된 이미지와 없는 이미지
```

### 9. API 계약 문서 유지보수

API 계약 문서는 이미 추가되어 있다.

```text
DOCS/ko/search-engine/API_CONTRACT_ko.md
DOCS/eng/search-engine/API_CONTRACT.md
```

다음 작업은 새 문서 추가가 아니라, 코드/테스트와 문서의 계약을 계속 맞추는 것이다.

```text
POST /api/v1/searches multipart request
POST /api/v1/analysis/search JSON request
SearchOption fields
query_source values
warning code handling
search-intent warning code handling
example responses
feature table missing behavior
거래량/거래대금 hard filter와 volume_pattern reranking의 역할 분리
```

### 10. 내부 문서 보강

현재 문서는 내부 pipeline 중심이다. 다음으로 보강할 문서:

```text
warning code별 의미와 처리 방식
query_source별 의미와 reranking 차이
feature_table_not_found 상황 설명
image_extracted와 db_ohlcv_with_image_tail 차이
OpenCV 추출 품질 기준
reranking score component 설명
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

OpenAI search-intent smoke test:

```powershell
.venv\Scripts\python.exe scripts\openai_search_intent_smoke.py "BTCUSDT 1h에서 마지막에 거래량이 터지면서 비슷하게 오른 구간" --backend openai --debug --date-start 2024-01-01T00:00:00+00:00 --date-end 2024-01-03T00:00:00+00:00
```

관찰 결과:

```text
"거래대금 100억 이상" -> KRW 기준 금액이라 FX/quote asset 변환 정책 없이는 unsupported_search_intent
"BTC 1시간봉에서 선물만 보고 ETH는 제외, 거래량 모양도 비슷" -> symbol/interval/market_type/exclude_symbols/volume_pattern 정상 추출
"마지막에 거래량이 터지면서 비슷하게 오른" -> min_volume_spike_ratio=2.0, price_shape=0.4, volume_pattern=0.3
마지막 spike 위치 hard filter는 MVP schema에 없어 unsupported_search_intent로 남김
```

multipart endpoint smoke test:

```powershell
.venv\Scripts\python.exe scripts\search_endpoint_smoke.py testImg\testImg1.jpg --repository-backend memory --metadata-backend heuristic --symbol BTCUSDT --interval 1h --date-start 2024-01-01T00:00:00+00:00 --date-end 2024-01-03T00:00:00+00:00 --top-k 2
```

관찰 결과:

```text
http_status=200
status=ok
query_source=db_ohlcv
results=2
warning=development_adapter
```

사용자가 `testImg/testImg1.jpg`를 OpenAI API로 전송해도 된다고 명시 승인한 뒤 실제 OpenAI metadata endpoint smoke도 완료했다.

memory repository 기준:

```powershell
.venv\Scripts\python.exe scripts\search_endpoint_smoke.py testImg\testImg1.jpg --repository-backend memory --metadata-backend openai --intent-backend heuristic --top-k 3
```

```text
http_status=200
status=ok
metadata=symbol GUAUSDT, interval 1d, range 2026-04-12 ~ 2026-06-21 Asia/Seoul
query_source=image_extracted
warning=missing_chart_metadata visible_start_time/visible_end_time uncertain
warning=db_ohlcv_not_found
warning=image_extracted_fallback
warning=development_adapter
results=3 memory fixture candidates
```

auto repository 기준:

```powershell
.venv\Scripts\python.exe scripts\search_endpoint_smoke.py testImg\testImg1.jpg --repository-backend auto --metadata-backend openai --intent-backend heuristic --top-k 3
```

```text
http_status=200
status=ok
metadata=symbol GUAUSDT, interval 1d, range 2026-04-12 09:00 ~ 2026-06-21 09:00 Asia/Seoul
query_source=image_extracted
warning=missing_chart_metadata visible_start_time/visible_end_time uncertain
warning=db_ohlcv_partial_coverage actual=19, expected~=70, coverage=0.27, end_gap~=51 days
warning=image_extracted_fallback
results=3 actual pgvector candidates
top candidates observed: ARKUSDT, LINKUSDT, AVAXUSDT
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
