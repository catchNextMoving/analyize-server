# Chart Interpretation Policy

[Documentation map](../INDEX.md) · [End-to-end flow](../PIPELINE.md)

## Image admission evidence

The local structural detector checks repeated bodies with centered wicks, or dense narrow two-color candle evidence in a detected plot. All images without sufficient candle evidence use the same replacement response; there is no separate “not a chart” versus “uncertain” classification. Color themes, compression, overlays and extremely narrow candles can also require a replacement. Synthetic tests and the local chart corpus do not establish production-wide accuracy. OpenCV is required for image admission; processing is bounded by a 2400-pixel longest edge and a candidate limit. Validation elapsed time is recorded under `image_validation`.

Zoomed color charts have an additional structural path in `sparse_candles.py`. It separates dominant body colors from nearby indicator colors, groups body fragments by shared horizontal bounds, and checks centered wick pixels without requiring a body to be taller than it is wide or deleting long vertical candles. Narrow, desaturated wick pixels are checked only next to an already detected body. Admission still requires at least eight distinct observed body/wick pairs on a consistent width/spacing lattice, covering at least half the inferred slots and a material horizontal and vertical span. A shape quality score or interpolated output alone never grants admission. Component and candidate limits bound this path as well.

The same observed sequence supplies sparse-chart pixel/periodic candle counts and visible candle endpoints. Dense and monochrome paths retain their existing evidence rules. On portrait images, if a color-based crop loses short candles, the detector compares it with a wider layout candidate after price/volume separation. The wider candidate wins only with an independently confirmed sparse sequence and materially more directly observed candles. It retains `price_volume_split` when applicable, otherwise reports `sparse_candle_panel`.

## Chart Metadata Extraction

Fields to extract from the image:

```text
symbol
exchange
interval
visible_start_time
visible_end_time
chart_type
confidence
uncertain_fields
```

The metadata extractor is selected with `METADATA_EXTRACTOR_BACKEND`. The safe default is `local_ocr`.

```text
local_ocr
  - uses structured source fields and reads the instrument and active interval from chart pixels
  - decodes images and writes debug crops with OpenCV
  - reads symbol, interval, and x-axis tick text with RapidOCR ONNX runtime
  - estimates date_range with a rule parser

hybrid
  - calls OpenAI vision for eligible requests when local OCR leaves metadata missing or cannot confirm the required chart labels
  - safely falls back to local_ocr when OPENAI_API_KEY is absent
  - enable only after product policy and user consent allow external image transfer

openai
  - uses local_ocr as the fallback and fills missing source metadata with OpenAI vision
  - requires OPENAI_API_KEY
```

The OpenAI vision prompt supports stock, ETF, index, commodity, forex, and cryptocurrency source charts and does not convert a source instrument name into a cryptocurrency symbol.

An attached image must show both a candlestick plot and readable evidence of the source instrument and active supported timeframe. Text hints and request fields can fill metadata values, but cannot establish that the labels are present. Ambiguous selections and missing labels return `needs_clarification` with `missing_fields=["image"]` and `image_replacement_required` before intent resolution or market lookup. A visible date range is optional for pixel-based extraction.

KRW-market screenshots can use a Korean recognizer for labels such as 일 and 주. Docker prepares its weights at build time. For a local OCR installation, run `python scripts/prepare_korean_ocr.py` once after installing the OCR extra. The chart legend can identify a venue and resolution directly. Tab selection uses label contrast, selection borders and underlines. Indonesian price labels distinguish hourly `j` and daily `H` from English hour labels. When a pair-switch icon resembles part of the ticker, OCR reads the ticker again with the icon excluded.

Local OCR uses a process-local, bounded pool of independent RapidOCR instances. The default pool size is one; deployment can increase it through `OCR_ENGINE_POOL_SIZE` to run multiple OCR calls concurrently without sharing one mutable model instance. A request waits only within its remaining search-operation budget for a pool slot.

Server implementation:

```text
ChartMetadataExtractor
  - fallback extractor used by LocalChartMetadataExtractor
  - request field > filename/prompt hint precedence

OpenAIChartMetadataExtractor
  - fills source instrument name, asset class, interval, and date range in hybrid/openai modes

LocalChartMetadataExtractor
  - local-first stage used by every metadata backend
  - for the instrument and interval, uses structured source fields, then visible labels, then text hints
  - estimates the visible date range by linearly interpolating x-axis tick positions
```

The server returns `needs_clarification` when an attached image lacks the required visual evidence or when required search metadata is missing. The extractor internally tracks `symbol`, `interval`, and `date_range`, but public response fields use the following closed set:

```text
missing_fields:
- symbol
- timeframe
- asset_class
- instrument_type
- product_form
- image
```

Public responses map internal `interval` to `timeframe`. If there is no date range and no image from which to reconstruct the query pattern, they use `image` rather than exposing internal `date_range`.

The aggregate local OCR confidence remains a diagnostic summary across symbol, interval, time ticks, and date range. Field acceptance is evaluated independently. A directly read interval uses the confidence of its matching OCR/visual candidate. When the interval is inferred from date-range duration and candle count, the local extraction records a fit confidence derived from duration error and time-tick confidence; the adapter evaluates that explicit confidence instead of looking for a nonexistent OCR interval candidate. An inferred date range still requires at least two sufficiently confident time ticks. A low aggregate score adds `low_metadata_confidence` but does not discard another field whose own evidence passes the threshold. Hybrid mode can also request visual confirmation when image labels are unresolved. Local-only mode continues with accepted fields and independently usable image-shape evidence or asks the user for clarification.

A resolved supported listing, timeframe and date range permit DB OHLCV lookup. A pair read from an image without a venue can identify a [unique catalog listing](../market_data/POLICY.md#source-identity). If the listing remains unresolved, the displayed venue does not match, or the date range is missing, the search uses the chart pixels. A resolved listing follows the existing [coverage and image-tail rules](../query_preparation/POLICY.md).

Date ranges are the one field where approximate inference is allowed. Local interpolation requires at least two usable x-axis date ticks. Date parsing consumes the complete label: a clipped year such as `6-09-03 09:00` must not be reinterpreted as June 9, and an invalid full date must not fall back to a valid substring. When fewer than two usable ticks remain, local OCR leaves the date range unresolved; otherwise it may estimate `visible_start_time` and `visible_end_time`, returning `date_range_is_inferred=true` and `date_range_inference_reason`. An unresolved date range can still use the image-shape path and does not invent a DB lookup period.

For Korean mobile stock charts, selected `일` and `주` tabs map to `1d` and `1w`. The x-axis parser accepts `YY/MM/DD` and `MM/DD`, increments the year when the month order rolls from December to January, and selects the dominant bottom tick row so annotation dates on highs or lows are not mixed into the time axis.

Source-chart metadata is preserved in both `input_pattern.sourceChart` and `search_context.sourceChart`. `sourceChart` includes `assetClass`, `instrumentName`, `symbol`, `exchange`, `interval`, `dateRange`, `instrumentType`, `chartType`, `confidence`, `visibleTimeTicks`, and `dateRangeIsInferred`. The source chart symbol and candidate search symbols are different concepts; a visually confirmed external instrument name can support `ANY_SYMBOL` without a catalog symbol.

When the chart image does not explicitly show a timezone, the default timezone is `OPENAI_METADATA_TIMEZONE`. The default is `Asia/Seoul`. Daily candles shown as `09:00` in mobile Binance-style screenshots are interpreted with this default timezone.


## Image Fallback Shape Extraction

The OpenCV extractor restores the normalized structure required by embedding, not a fake market price history.

Returned unit:

```text
CandleFeaturePoint
- price_level
- signed_body_ratio
- upper_wick_ratio
- lower_wick_ratio
- volume_ratio(optional)
```

Quality fields:

- chart_region_method
- chart_region_confidence
- chart_region_fallback_used
```text
ImageExtractionQuality
- chart_region_detected
- candle_count_estimate
- body_detection_ratio
- wick_detection_ratio
- quality_score
```

If shape points cannot be produced, full image fallback stops before candidate search and returns `needs_clarification`, `missing_fields=["image"]`, and `image_candle_extraction_failed`. A fully populated target vector can still be low quality when direct detection coverage is poor and interpolation supplied most points. A shape `quality_score` below `0.35` is never used for a full search or a recent-tail patch. This low-quality case returns the same clarification state with `low_image_quality`. A low-quality tail patch is skipped and the usable DB source remains unchanged. Optional warning messages are diagnostics only; clients localize and branch from the status, warning code, and missing field.

Price-panel detection resolves the price-panel boundary before candle extraction. On portrait mobile screenshots it first uses repeated long vertical grid lines; colored foreground is the second initial detection method, and `layout_fallback` supplies an initial candidate only when both fail. Within that candidate, cleaned candle-color row activity is checked for a sustained inactive gap with price evidence above and volume evidence below. When found, the boundary is trimmed at the gap and reported as `price_volume_split`; otherwise the initial boundary is retained. `chart_region_detected` is true only for evidence-backed detection, while `chart_region_fallback_used` records an unrefined layout estimate separately. A fallback can still be usable when direct candle evidence passes the same quality threshold. Separating the volume panel at this stage prevents volume bars from becoming false low-price candles.

Image-shape extraction first looks for repeated same-color body rectangles in the detected price panel. Their centers establish a regular candle lattice before resampling; body width alone does not establish candle count. The detector uses supported red/green and red/blue palettes, bounded per-slot candidates, and continuity between observed candle extents to reject detached labels and overlays. Wick endpoints must connect to the same-color stem at that candle's center, with at most a one-pixel interruption. Body bounds always remain inside the measured high/low bounds. Candidate selection does not smooth observed price moves.

This path requires at least eight observed slots and 55% coverage; an unobserved run longer than the larger of three slots or 12% of the sequence rejects the structural path. Missing accepted slots are interpolated, but only observed slots contribute direct-detection and wick evidence. The sequence supplies both count and shape from the same cached preprocessing. Unresolved palettes, spacing, or coverage retain the existing binned color and contour/monochrome fallbacks. The binned color path also restricts wicks to stems attached to the selected body. Monochrome floating controls are excluded as before.

Image price levels preserve relative vertical distance through linear min-max normalization; no power curve alters the shape. Measured wick display geometry is kept separately from the four search channels. Very thin candles whose body and wick have indistinguishable width cannot provide a reliable internal body boundary: the extractor retains observed endpoints instead of synthesizing a dominant wick ratio. The quality score is a coverage/evidence heuristic, not a calibrated probability of correct OHLC recovery. OCR confidence remains separate. JPEG compression, overlapping indicators, and indistinguishable pixels can still limit recovery; byte preservation upstream prevents additional loss but cannot restore missing source detail.

Initial requests do not accept `search_options.window_size`. Image fallback always resolves candle count from the following chart evidence before choosing an internal fixed-window size:

1. OCR of a standalone candle-count badge near the chart's upper-right corner; compact near-square price-axis or current-candle markers are excluded
2. Observed regular body-center lattice; when unavailable, repeating x-axis pitch derived from vertical edge energy in the price panel
3. Calendar or weekday candle count derived from interval and date range
4. Pixel candidates from colored and monochrome connected components

A badge value wins when it is consistent with the recognized time range. Without a badge, the x-axis periodic estimate is combined with the temporal estimate. When temporal evidence is absent on a price/volume-split mobile chart, the median distance between detected candle centers is the primary physical pitch only when enough runs cover a material fraction of the visible chart and their gaps are consistent. Body width is not treated as candle pitch; it is retained only as a low-confidence fallback when center spacing cannot be established. Spectral and paired-edge candidates are scored against this physical estimate with its confidence, so weak width evidence cannot overrule stronger periodic evidence. This prevents merged connected components from imposing an artificial ceiling while avoiding a fixture-specific count constant. If the physical estimate is unavailable or has no nearby periodic support, the connected-component count remains a lower bound for the bounded periodic fallback. A connected-component estimate is discarded when dense candles have merged and it is materially smaller than the other evidence. The resolved count maps to the nearest supported fixed-window size among `12, 24, 48, 72, 96, 120, 144`. Plain image enlargement is not part of the default path because it does not add source information.

If all count evidence is absent or unreliable, the extractor does not probe or default to a 48-candle window. It stops before running shape strategies or candidate search and returns the image-extraction clarification contract above.

The remaining production hardening work is to expand regression fixtures for brokerage-specific panel layouts and candle color thresholds.


[Manual image/OCR verification](code/LOCAL_VERIFICATION.md)

[Korean counterpart](../../../ko/search-engine/chart_interpretation/POLICY_ko.md)
