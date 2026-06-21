# New Session Handoff: Local Chart Metadata Extraction

## Current Baseline

```text
00a0b07 feat: 검색엔진 MVP 파이프라인 연결
```

This commit was pushed to:

```text
origin/main
```

The search-engine MVP pipeline is now connected end to end. The next session should not continue from the old implementation handoff. Start from this new task: evaluate whether image metadata extraction can be moved from OpenAI vision to a cheaper local OpenCV/OCR-based path.

## What Is Already Working

The current pipeline can run:

```text
multipart image request
-> OpenAI image metadata extraction
-> DB OHLCV coverage check
-> image-extracted fallback when DB coverage is insufficient
-> pgvector candidate retrieval
-> reranking
-> structured response
```

`testImg/testImg1.jpg` was already smoke-tested with OpenAI metadata extraction after explicit user approval to upload that image to OpenAI.

Observed result:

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

Validation before the last commit:

```powershell
.venv\Scripts\python.exe -m pytest
45 passed
```

## New Session Goal

Evaluate and, if feasible, implement a local chart metadata extraction backend that reduces OpenAI vision usage.

Primary question:

```text
Can testImg/testImg1.jpg produce symbol, interval, and visible date range
without OpenAI image metadata extraction?
```

Expected approach:

```text
OpenCV: detect chart/text regions and crop candidate UI areas
OCR: read symbol, interval, and x-axis date tick text
Rule parser: normalize OCR text into Search metadata
Fallback: use OpenAI only when local confidence is too low or fields are missing
```

Do not assume OpenCV alone is enough. OpenCV is good for region detection and image structure. Text metadata probably needs OCR.

## Recommended Work Order

### 1. Inspect Current Image

Use `testImg/testImg1.jpg` as the first fixture.

Check visually and programmatically:

```text
where the symbol appears
where the interval appears
where x-axis date ticks appear
whether there is enough visible text resolution for OCR
whether the image is mobile/desktop style
whether dark theme assumptions hold
```

Useful existing code:

```text
app/features/chart_image.py
```

Existing OpenCV extraction currently focuses on candle shape, not metadata text.

### 2. Check Available OCR Options

Prefer local OCR only if setup and accuracy are reasonable.

Potential options:

```text
pytesseract + installed Tesseract binary
PaddleOCR
EasyOCR
OpenCV template/rule parsing for very narrow UI cases
```

Things to verify before committing to a library:

```text
Can it run in this environment?
Does it need a heavy model download?
Does it work on Korean/English/number mixed chart UI?
Can it read small x-axis date ticks?
What is the runtime cost per request?
```

If network or model downloads are needed, ask for approval through the normal tool flow.

### 3. Build A Local Metadata Experiment First

Before wiring a production backend, create a small experiment script.

Suggested script:

```text
scripts/local_metadata_smoke.py
```

Suggested output:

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

Good debug artifacts:

```text
crop of top-left/top-bar text region
crop of x-axis tick region
thresholded OCR image
detected chart bounds
```

Debug images should be written inside the workspace, for example:

```text
.tmp/local_metadata_debug/
```

### 4. Compare Against OpenAI Result

The OpenAI baseline for `testImg1` is:

```text
symbol: GUAUSDT
interval: 1d
visible date range: approximately 2026-04-12 to 2026-06-21 Asia/Seoul
uncertain fields: visible_start_time, visible_end_time
```

The local extractor does not need to beat OpenAI at first. It should answer:

```text
Can symbol be read reliably?
Can interval be read reliably?
Can at least 2-3 x-axis date ticks be read?
Can visible range be inferred from ticks?
What confidence threshold should trigger OpenAI fallback?
```

### 5. Wire Backend Only If Smoke Test Is Promising

If local extraction is good enough, add a new metadata backend, for example:

```text
METADATA_EXTRACTOR_BACKEND=local_ocr
```

Possible class:

```text
LocalChartMetadataExtractor
```

Likely file:

```text
app/features/chart_metadata_ocr.py
```

Then update:

```text
app/services/analysis_service.py
app/core/config.py
.env.example
tests/
DOCS/ko/search-engine/PIPELINE_ko.md
DOCS/eng/search-engine/PIPELINE.md
```

## Important Design Policy

Recommended production policy:

```text
1. Structured request fields from frontend/main server
2. Filename / prompt / context hints
3. Local OpenCV/OCR metadata extractor
4. OpenAI vision fallback only when local extraction is low-confidence or missing required fields
```

OpenAI should remain available as a fallback because local OCR can fail on:

```text
small text
blurred screenshots
cropped UI
different exchange layouts
indicator overlays
light theme
non-English UI
mobile screenshots with compressed text
```

## Useful Commands

Run tests:

```powershell
.venv\Scripts\python.exe -m pytest
```

Run current OpenAI metadata smoke:

```powershell
.venv\Scripts\python.exe scripts\openai_metadata_smoke.py testImg\testImg1.jpg
```

Run endpoint smoke with OpenAI metadata:

```powershell
.venv\Scripts\python.exe scripts\search_endpoint_smoke.py testImg\testImg1.jpg --repository-backend auto --metadata-backend openai --intent-backend heuristic --top-k 3
```

Run OpenCV candle-shape quick check:

```powershell
.venv\Scripts\python.exe -c "from pathlib import Path; from app.features.chart_image import ImageShapeExtractor, ExtractedChartMetadata; from app.domain.enums import CandleInterval; from app.schemas.analysis import DateRange; from datetime import datetime, timezone; data=Path('testImg/testImg1.jpg').read_bytes(); meta=ExtractedChartMetadata(symbol='GUAUSDT', interval=CandleInterval.ONE_DAY, date_range=DateRange(start_time=datetime(2026,4,12,9,tzinfo=timezone.utc), end_time=datetime(2026,6,21,9,tzinfo=timezone.utc)), warnings=[]); r=ImageShapeExtractor().extract_shape_points(meta, data, 48); print({'points': len(r.points), 'quality': r.quality.quality_score, 'warnings': [(w.code.value, w.message) for w in r.warnings]})"
```

## User Preference Notes

The user wants direct implementation and verification, not broad abstract planning.

When starting the next session:

```text
Do not redo the previous MVP pipeline work.
Do not spend time explaining why OpenAI metadata works.
Focus on whether OpenCV/OCR can replace or reduce OpenAI vision metadata extraction cost.
```

If the local extractor performs poorly, say so plainly and recommend an OpenAI fallback policy rather than forcing a brittle implementation.
