# Local Search Engine Verification

These commands run from the repository root. They are manual developer checks, separate from the [processing pipeline](../../PIPELINE.md) and [code structure](../../code/CODE_STRUCTURE.md). Example results below are previously recorded fixture observations, not production measurements or newly executed checks.

Korean document: [로컬 검증](../../../../ko/search-engine/chart_interpretation/code/LOCAL_VERIFICATION_ko.md)

OpenAI smoke checks send the supplied image to the provider and can incur charges. They are manual only; automated tests use fakes and must not call paid providers.

## 1. Local OCR Metadata Smoke Test

Prepare the locked local development environment with the development, vision, and OCR extras.

```powershell
uv sync --frozen --extra dev --extra vision --extra ocr
```

Run the smoke test with one image file.

```powershell
uv run --frozen python scripts\local_metadata_smoke.py testImg\testImg1.jpg
```

Observed result for `testImg/testImg1.jpg`:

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

Automated local-image regressions additionally cover Binance mobile `1h`, `4h`, and `1d` selections, compressed JPEG variants, a Korean stock chart, and an unlabeled light-theme desktop chart. Time-axis parsing first restricts candidates to numeric date/time syntax and calendar-valid month/day/time values, then ranks rows by the number of timestamps that can actually be resolved. Consequently embedded indicator labels and a larger row of price-like decimals cannot outvote a smaller real date-tick row.

Endpoint smoke:

```powershell
uv run --frozen python scripts\search_endpoint_smoke.py testImg\testImg1.jpg --repository-backend auto --metadata-backend local_ocr --intent-backend heuristic --top-k 3
```

This smoke verifies that the pipeline starts with `query.symbol=GUAUSDT`, `query.interval=1d`, `query.range_start=2026-04-12T09:00:00+09:00`, and `query.range_end=2026-06-21T09:00:00+09:00` without an OpenAI call.

### Recognition regression gate

Run synthetic regressions in CI and the local image corpus when changing admission, panel detection, count estimation, or date parsing:

```powershell
.venv\Scripts\python.exe -m pytest -q -m "not integration and not local_regression"
.venv\Scripts\python.exe -m pytest -q -m local_regression
```

`tests/test_sparse_chart_recognition.py` covers broad short bodies, large breakout candles, indicator crossings, dark/light and alternate-color themes, JPEG compression/downscaling, rectangles without centered wicks, insufficient candle evidence, clipped dates, and integrated/progressive preparation. An optional private fixture at `testImg/brusdt_daily.jpg` covers the reported BRUSDT daily screenshot through real local OCR and input-pattern creation with memory repositories. Keep this screenshot under ignored `testImg`; synthetic fixtures provide the CI coverage. Its original resolves a 16-candle sequence and a 12-point search window, while the clipped date remains unresolved. Successful local preparation is not evidence of production DB results or deployed E2E success.

The BRUSDT test also shrinks the image to 48% with Lanczos and encodes JPEG quality 60. It compares normalized close levels against body edges measured on the original, including the sharp rise and reversal. Synthetic negative cases place a full-height grid line through colored rectangles on light and dark backgrounds.

## 2. OpenAI Metadata Smoke Test

To test only OpenAI metadata extraction, set these values in `.env`.

```text
METADATA_EXTRACTOR_BACKEND=openai
OPENAI_API_KEY=...
OPENAI_METADATA_MODEL=gpt-5.5
OPENAI_REQUEST_TIMEOUT_SECONDS=20
```

Run the smoke test with one image file.

```powershell
.venv\Scripts\python.exe scripts\openai_metadata_smoke.py C:\path\to\chart.png
```

The output includes:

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

[Korean counterpart](../../../../ko/search-engine/chart_interpretation/code/LOCAL_VERIFICATION_ko.md)
