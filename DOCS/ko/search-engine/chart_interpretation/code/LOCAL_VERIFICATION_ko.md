# 검색엔진 로컬 검증

명령은 저장소 루트에서 실행한다. 개발자가 직접 수행하는 검증 방법이며, [처리 파이프라인](../../PIPELINE_ko.md)과 [코드 구조](../../code/CODE_STRUCTURE_ko.md)는 별도 문서에서 설명한다. 아래 예시 결과는 기존 fixture 관찰 기록이며 운영 측정이나 이번에 새로 실행한 검증 결과가 아니다.

영문 문서: [Local verification](../../../../eng/search-engine/chart_interpretation/code/LOCAL_VERIFICATION.md)

OpenAI smoke test는 첨부 이미지를 외부 제공자에게 보내며 비용이 발생할 수 있다. 수동 검증에만 사용하고, 자동 테스트에서는 가짜 구현으로 대체해 유료 제공자를 호출하지 않는다.

## 1. Local OCR Metadata Smoke Test

개발, vision, OCR extra가 포함된 잠금 기반 로컬 개발 환경을 준비한다.

```powershell
uv sync --frozen --extra dev --extra vision --extra ocr
```

이미지 파일 하나로 smoke test를 실행한다.

```powershell
uv run --frozen python scripts\local_metadata_smoke.py testImg\testImg1.jpg
```

`testImg/testImg1.jpg` 기준 검증 결과:

```text
symbol: GUAUSDT
interval: 1d
date_range: 2026-04-12 09:00 ~ 2026-06-21 09:00 Asia/Seoul
confidence: 0.839
visible_time_ticks:
  - 4-12 09:00
  - 2026-05-1009:00
  - 2026-06-0709:00
```

자동 로컬 이미지 회귀 테스트는 Binance 모바일 `1h`, `4h`, `1d` 선택 상태, JPEG 압축본, 국내주식 차트, metadata가 표시되지 않은 라이트 테마 데스크톱 차트를 추가로 검증한다. 시간축 parser는 먼저 숫자로만 구성된 날짜·시간 문법과 실제로 유효한 월·일·시간 값만 후보로 허용하고, 실제 timestamp로 해석되는 후보 수가 많은 행을 선택한다. 따라서 지표 범례뿐 아니라 가격처럼 보이는 소수 행이 실제 날짜 tick 행보다 후보가 많아도 시간축으로 선택되지 않는다.

endpoint smoke:

```powershell
uv run --frozen python scripts\search_endpoint_smoke.py testImg\testImg1.jpg --repository-backend auto --metadata-backend local_ocr --intent-backend heuristic --top-k 3
```

이 smoke는 OpenAI 호출 없이 `query.symbol=GUAUSDT`, `query.interval=1d`, `query.range_start=2026-04-12T09:00:00+09:00`, `query.range_end=2026-06-21T09:00:00+09:00`로 파이프라인에 진입하는지 확인한다.

### 인식 회귀 검증

이미지 검증, panel 탐지, 캔들 수 추정, 날짜 parsing을 변경하면 CI용 합성 회귀 테스트와 로컬 실제 이미지 자료를 함께 실행한다.

```powershell
.venv\Scripts\python.exe -m pytest -q -m "not integration and not local_regression"
.venv\Scripts\python.exe -m pytest -q -m local_regression
```

`tests/test_sparse_chart_recognition.py`는 넓고 짧은 몸통, 큰 급등 캔들, 겹친 보조선, 다크·라이트 및 다른 색상 테마, JPEG 압축·축소, 중앙 꼬리가 없는 사각형, 캔들 근거 부족, 잘린 날짜, 통합·progressive 준비 흐름을 검증한다. 선택적 비공개 fixture인 `testImg/brusdt_daily.jpg`는 보고된 BRUSDT 일봉 스크린샷을 실제 로컬 OCR과 메모리 저장소 기반 input-pattern 생성까지 검사한다. 해당 스크린샷은 Git에서 제외된 `testImg`에 두고 CI는 합성 fixture를 사용한다. 원본은 16개 캔들 배치와 12-point 검색 window로 해석하며 잘린 날짜는 미확정으로 유지한다. 로컬 준비 성공은 운영 DB 결과나 배포 E2E 성공 근거가 아니다.

BRUSDT 회귀는 원본을 Lanczos로 48% 축소한 JPEG 품질 60 이미지에서도 급등과 반락을 확인한다. 원본 몸통 경계에서 직접 읽은 정규화 종가와 추출값을 비교한다. 합성 음성 사례는 밝은 배경과 어두운 배경에서 세로 격자선이 유색 사각형을 관통하는 화면이다.

## 2. OpenAI Metadata Smoke Test

OpenAI metadata extraction만 단독으로 확인하려면 아래 환경값을 `.env`에 넣는다.

```text
METADATA_EXTRACTOR_BACKEND=openai
OPENAI_API_KEY=...
OPENAI_METADATA_MODEL=gpt-5.5
OPENAI_REQUEST_TIMEOUT_SECONDS=20
```

이미지 파일 하나로 smoke test를 실행한다.

```powershell
.venv\Scripts\python.exe scripts\openai_metadata_smoke.py C:\path\to\chart.png
```

출력에는 아래 값이 포함된다.

```text
symbol
exchange
interval
date_range
chart_type
confidence
uncertain_fields
visible_time_ticks
date_range_is_inferred
date_range_inference_reason
missing_fields
warnings
```

[영문 문서](../../../../eng/search-engine/chart_interpretation/code/LOCAL_VERIFICATION.md)
