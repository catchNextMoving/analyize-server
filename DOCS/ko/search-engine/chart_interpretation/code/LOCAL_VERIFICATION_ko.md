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
