# 새 세션 인수인계: 로컬 차트 메타데이터 추출

## 현재 기준 커밋

```text
00a0b07 feat: 검색엔진 MVP 파이프라인 연결
```

이 커밋은 아래 원격에 push 완료된 상태다.

```text
origin/main
```

검색엔진 MVP 파이프라인은 end-to-end로 연결되었다. 다음 세션에서는 이전 구현 handoff를 이어서 보지 말고, 이 새 작업에서 시작하면 된다. 목표는 이미지 메타데이터 추출을 OpenAI vision에 계속 의존하지 않고, 더 저렴한 로컬 OpenCV/OCR 기반 경로로 줄일 수 있는지 검증하는 것이다.

## 이미 동작하는 것

현재 파이프라인은 아래 흐름으로 끝까지 돈다.

```text
multipart image request
-> OpenAI 이미지 메타데이터 추출
-> DB OHLCV coverage 판단
-> DB coverage 부족 시 image-extracted fallback
-> pgvector 후보 검색
-> reranking
-> structured response
```

`testImg/testImg1.jpg`는 사용자가 OpenAI API 업로드를 명시 승인한 뒤, 실제 OpenAI metadata extraction 경로로 smoke test를 완료했다.

관찰 결과:

```text
metadata: GUAUSDT / 1d / 2026-04-12 09:00 ~ 2026-06-21 09:00 Asia/Seoul
status: ok
query_source: image_extracted
warning: missing_chart_metadata
warning: db_ohlcv_partial_coverage
coverage: actual=19, expected~=70, coverage=0.27
fallback: image_extracted_fallback
results: 3 actual pgvector candidates
top candidates: ARKUSDT, LINKUSDT, AVAXUSDT
```

마지막 커밋 전 검증:

```powershell
.venv\Scripts\python.exe -m pytest
45 passed
```

## 새 세션 목표

OpenAI vision 사용량을 줄일 수 있는 로컬 차트 메타데이터 추출 backend를 검증하고, 가능하면 구현한다.

핵심 질문:

```text
testImg/testImg1.jpg에서 OpenAI 이미지 메타데이터 추출 없이
symbol, interval, visible date range를 뽑을 수 있는가?
```

예상 접근:

```text
OpenCV: 차트/텍스트 영역 탐지 및 후보 UI 영역 crop
OCR: symbol, interval, x축 날짜 tick 텍스트 읽기
Rule parser: OCR 텍스트를 검색 metadata로 정규화
Fallback: local confidence가 낮거나 필수 필드가 누락되면 OpenAI 사용
```

OpenCV만으로 충분하다고 가정하지 말 것. OpenCV는 영역 탐지와 이미지 구조 추출에 강하고, 텍스트 메타데이터는 대체로 OCR이 필요하다.

## 추천 작업 순서

### 1. 현재 이미지 확인

첫 fixture는 `testImg/testImg1.jpg`를 사용한다.

시각적으로, 그리고 프로그램으로 확인할 것:

```text
symbol이 어디에 표시되는지
interval이 어디에 표시되는지
x축 date tick이 어디에 표시되는지
OCR이 가능할 만큼 텍스트 해상도가 충분한지
모바일/데스크톱 스타일인지
dark theme 가정이 맞는지
```

관련 기존 코드:

```text
app/features/chart_image.py
```

현재 OpenCV 추출은 candle shape 중심이고, metadata text 추출은 아직 하지 않는다.

### 2. 사용 가능한 OCR 옵션 확인

설치와 정확도가 괜찮을 때만 로컬 OCR을 우선한다.

후보:

```text
pytesseract + 설치된 Tesseract binary
PaddleOCR
EasyOCR
아주 좁은 UI 케이스에 대한 OpenCV template/rule parsing
```

라이브러리를 확정하기 전에 확인할 것:

```text
현재 환경에서 실행 가능한가?
무거운 모델 다운로드가 필요한가?
영문/숫자/한글이 섞인 차트 UI에서 동작하는가?
작은 x축 날짜 tick을 읽을 수 있는가?
요청당 runtime cost는 어느 정도인가?
```

네트워크나 모델 다운로드가 필요하면 tool policy에 따라 승인 요청을 해야 한다.

### 3. production backend보다 실험 스크립트 먼저 만들기

바로 서비스에 붙이지 말고 작은 실험 스크립트를 먼저 만든다.

추천 스크립트:

```text
scripts/local_metadata_smoke.py
```

추천 출력:

```json
{
  "symbol_candidates": [],
  "interval_candidates": [],
  "visible_time_tick_candidates": [],
  "date_range": null,
  "confidence": 0.0,
  "debug_images": []
}
```

좋은 debug artifact:

```text
top-left/top-bar 텍스트 영역 crop
x축 tick 영역 crop
threshold 처리된 OCR 이미지
탐지된 chart bounds
```

debug image는 workspace 내부에 저장한다.

```text
.tmp/local_metadata_debug/
```

### 4. OpenAI 결과와 비교

`testImg1`의 OpenAI baseline:

```text
symbol: GUAUSDT
interval: 1d
visible date range: 대략 2026-04-12 ~ 2026-06-21 Asia/Seoul
uncertain fields: visible_start_time, visible_end_time
```

처음부터 OpenAI보다 잘할 필요는 없다. 우선 아래 질문에 답하면 된다.

```text
symbol을 안정적으로 읽는가?
interval을 안정적으로 읽는가?
x축 날짜 tick을 최소 2~3개 읽는가?
tick 기반 visible range를 추정할 수 있는가?
어떤 confidence threshold에서 OpenAI fallback을 써야 하는가?
```

### 5. Smoke test가 괜찮을 때만 backend로 연결

로컬 추출 결과가 충분히 괜찮으면 새 metadata backend를 추가한다.

예:

```text
METADATA_EXTRACTOR_BACKEND=local_ocr
```

가능한 클래스:

```text
LocalChartMetadataExtractor
```

가능한 파일:

```text
app/features/chart_metadata_ocr.py
```

그 후 수정 대상:

```text
app/services/analysis_service.py
app/core/config.py
.env.example
tests/
DOCS/ko/search-engine/PIPELINE_ko.md
DOCS/eng/search-engine/PIPELINE.md
```

## 중요한 설계 정책

운영용 추천 정책:

```text
1. frontend/main server가 넘긴 structured request fields
2. filename / prompt / context hint
3. 로컬 OpenCV/OCR metadata extractor
4. local extraction confidence가 낮거나 필수 필드가 누락될 때만 OpenAI vision fallback
```

OpenAI는 fallback으로 남겨두는 것이 좋다. 로컬 OCR은 아래 케이스에서 실패할 수 있다.

```text
작은 텍스트
흐릿한 스크린샷
잘린 UI
거래소별 다른 layout
indicator overlay
light theme
비영어 UI
압축된 모바일 스크린샷
```

## 유용한 명령어

테스트:

```powershell
.venv\Scripts\python.exe -m pytest
```

현재 OpenAI metadata smoke:

```powershell
.venv\Scripts\python.exe scripts\openai_metadata_smoke.py testImg\testImg1.jpg
```

OpenAI metadata를 사용하는 endpoint smoke:

```powershell
.venv\Scripts\python.exe scripts\search_endpoint_smoke.py testImg\testImg1.jpg --repository-backend auto --metadata-backend openai --intent-backend heuristic --top-k 3
```

OpenCV candle-shape quick check:

```powershell
.venv\Scripts\python.exe -c "from pathlib import Path; from app.features.chart_image import ImageShapeExtractor, ExtractedChartMetadata; from app.domain.enums import CandleInterval; from app.schemas.analysis import DateRange; from datetime import datetime, timezone; data=Path('testImg/testImg1.jpg').read_bytes(); meta=ExtractedChartMetadata(symbol='GUAUSDT', interval=CandleInterval.ONE_DAY, date_range=DateRange(start_time=datetime(2026,4,12,9,tzinfo=timezone.utc), end_time=datetime(2026,6,21,9,tzinfo=timezone.utc)), warnings=[]); r=ImageShapeExtractor().extract_shape_points(meta, data, 48); print({'points': len(r.points), 'quality': r.quality.quality_score, 'warnings': [(w.code.value, w.message) for w in r.warnings]})"
```

## 사용자 선호 메모

사용자는 넓고 추상적인 설명보다 실제 구현과 검증을 선호한다.

다음 세션 시작 시:

```text
이전 MVP 파이프라인 작업을 다시 하지 말 것.
OpenAI metadata가 왜 동작하는지 설명하는 데 시간을 쓰지 말 것.
OpenCV/OCR이 OpenAI vision metadata extraction 비용을 대체하거나 줄일 수 있는지에 집중할 것.
```

로컬 extractor 성능이 좋지 않으면 억지 구현하지 말고, 실패 원인과 OpenAI fallback 정책을 명확히 제안한다.
