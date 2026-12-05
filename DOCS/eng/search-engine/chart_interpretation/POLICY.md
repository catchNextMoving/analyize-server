# Chart Interpretation Policy

[Documentation map](../INDEX.md) · [End-to-end flow](../PIPELINE.md)

## Image admission evidence

A thin guide above or below the entire price series can span both margins. If a blank horizontal strip separates that guide from the candles, the reader can exclude the guide and measure the original price pixels. The recovered plot must meet the padded-chart requirements and show repeated narrow wick tips. A line crossing candle bodies does not qualify for this fallback. If compression leaves faint marks around a guide, the stronger pixels must still form one continuous stroke of consistent width. A second line, a protruding label or distant marks can prevent recovery. When the upper-right corner sample is slightly discolored, the reader can retry with a background color confirmed by patches at three corners.

On landscape screenshots, a short price series can occupy one side of an otherwise uniform canvas. When the full-frame candle reader fails, it can measure the chart again after excluding uniform side margins. At least 12 fully observed candles must show a moving series with most opening prices close to the preceding close. Repeated small gaps are also allowed when all gaps stay within twice the usual pixel tolerance, their mean stays within a quarter of the average open-to-open move, at least three quarters of the forward joins are closer than the reversed joins, and narrow wick tips are visible. If a narrow fragment touches the image edge and the spacing of the complete candles places the next center outside the screenshot, the reader uses only the complete candles. The recovered positions remain in the original image coordinates.

The local structural detector checks repeated bodies with centered wicks, or dense narrow two-color candle evidence in a detected plot. All images without sufficient candle evidence use the same replacement response; there is no separate “not a chart” versus “uncertain” classification. Color themes, compression, overlays and extremely narrow candles can also require a replacement. Synthetic tests and the local chart corpus do not establish production-wide accuracy. OpenCV is required for image admission; processing is bounded by a 2400-pixel longest edge and a candidate limit. Validation elapsed time is recorded under `image_validation`.

Zoomed color charts have an additional structural path in `sparse_candles.py`. It separates dominant body colors from nearby indicator colors, groups body fragments by shared horizontal bounds, and checks centered wick pixels without requiring a body to be taller than it is wide or deleting long vertical candles. Narrow, desaturated wick pixels are checked only next to an already detected body. Admission still requires at least eight distinct observed body/wick pairs on a consistent width/spacing lattice, covering at least half the inferred slots and a material horizontal and vertical span. A shape quality score or interpolated output alone never grants admission. Component and candidate limits bound this path as well.

The same observed sequence supplies sparse-chart pixel/periodic candle counts and visible candle endpoints. Regular full-frame sequences use isolated bodies, centered wicks, and consistent spacing. A uniform light or dark panel can use luminance contrast, and hollow monochrome bodies use fill and adjacent open/close continuity. On narrow images, projecting wicks can establish a 2–4 pixel pitch even where bodies touch. A separate row of wickless volume bars with a shared baseline is excluded. On portrait images, if a color-based crop loses short candles, the detector compares it with a wider layout candidate after price/volume separation. The wider candidate wins only with an independently confirmed sparse sequence and materially more directly observed candles. It retains `price_volume_split` when applicable, otherwise reports `sparse_candle_panel`.

On monochrome charts with at least 24 observed bodies spaced five pixels or more apart, rasterization can shift neighboring centers in opposite directions. The reader accepts uneven adjacent spacing if every center fits one evenly spaced grid within 1.15 pixels and each adjacent gap is consistent with its pitch. This check uses the observed centers including both ends.

On a uniform monochrome panel, a thin side of a hollow body can disappear during rasterization. The reader can use the two horizontal ends when the opposite wall visibly joins them around an empty interior. At least 24 regularly spaced bodies must agree in count and position at two contrast levels, and at least 95% must agree in direction and open/close positions within two pixels. Centered wick and price-axis checks still apply. At lower contrast, both readings must also agree on the high and low within the same two-pixel tolerance for at least 95% of candles. Both readings use the full frame. Before accepting this lower-contrast reading, the detector checks for fainter vertical strokes outside the observed candle grid.

A compressed hollow candle can appear filled at low contrast. The reader accepts its hollow interpretation when at least three higher contrast cuts reveal the interior, its outline and both wicks stay within one pixel, and its opening and closing prices match the adjacent candles within two pixels. Both neighbors must favor that direction.

When compression removes different candles at different contrasts, a nearly complete regular grid can be checked across multiple thresholds. Each accepted slot needs two separated thresholds agreeing on direction and all four price positions within two pixels. The complete grid, consistent body widths, projecting wicks and outlying faint strokes are checked again.

JPEG blur can widen bodies or add narrow colored fringes to solid bars. Admission limits hue masks to pixels whose RGB channel spread exceeds a panel-wide Otsu threshold before checking dense components or bodies with centered wicks. If this loses weak wicks, broader hue masks can supply the sequence. This fallback checks whether the color cores consist predominantly of filled rectangles spread across the panel.

On a uniform background the detector can recognize a single thin continuous stroke or a ruled grid covering nearly all foreground pixels. It checks the full frame before selecting a price region, including any superimposed candles. For broad-mask wick evidence the body center must also contain strong color pixels. In dense plots, repeated segments in the same columns that end predominantly on two rows indicate grid lines. An otherwise empty plot containing only widely separated, solid vertical strokes of the same one- or two-pixel width requests a replacement image.

## Chart Metadata Extraction

The selected USDT title can carry its spot or perpetual label inside the ticker text or in a neighboring OCR box on the same row. A separate badge must sit immediately to the right and identify one market with sufficient confidence. Conflicting same-row badges and off-title navigation leave the OCR market unresolved. Structured source fields take precedence.

A complete high-confidence pair title in the upper left can identify a USDT market, including `BAT / USDT` and `VET-USDT`. A venue prefix in the same title, such as `BYBIT:XVG/USDT` or `KRAKEN:IDUSDT`, can identify the source exchange when it agrees with the requested symbol and asset class. An explicit external venue uses the image when its candles are unavailable. Amounts and pairs labeled as comparisons or watchlist entries do not identify the source chart.

If compression removes wick color, the sparse detector can supplement colored wick observations with narrow luminance peaks or troughs on both sides of a centered stem. It checks for a visible endpoint and filters persistent vertical grid lines. Direct color evidence remains available for candles clipped by the panel. The accepted sequence supplies centers and body widths for native OHLC measurement before resampling. A faint terminal doji can extend a dense time axis when multiple body rows and an attached colored wick support the last slot.

On a fitted dense candle grid, the first or last bodies can extend into the top 7% of the panel. The reader checks up to three consecutive grid positions at either end. Each position needs a centered body of the measured width, narrow upper and lower wicks, and an open or close that joins the adjacent observed candle within pixel tolerance. A missing or ambiguous body breaks the chain. Hidden candles and toolbar marks supply no endpoint price.

If the crop cuts through a volume panel, a row of rectangular bar tops can share the bottom edge. The dense reader excludes those rectangles before choosing the price path when their heights vary across the grid and separate wick-bearing price bodies occur above them at multiple matching times. A missing price candle can then stay unobserved.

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
  - trusts request fields and filename/prompt hints first
  - decodes images and writes debug crops with OpenCV
  - reads symbol, interval, and x-axis tick text with RapidOCR ONNX runtime
  - accepts explicit USDT pair labels with a one-letter base or digits, including `WUSDT` and `1INCHUSDT`. A numeric USDT amount cannot identify the source. A ticker named only for candidate exclusion supplies no source hint.
  - estimates date_range with a rule parser

hybrid
  - calls OpenAI vision only when local_ocr still has missing fields
  - safely falls back to local_ocr when OPENAI_API_KEY is absent
  - enable only after product policy and user consent allow external image transfer

openai
  - uses local_ocr as the fallback and fills missing source metadata with OpenAI vision
  - requires OPENAI_API_KEY
```

The OpenAI vision prompt supports stock, ETF, index, commodity, forex, and cryptocurrency source charts and does not convert a source instrument name into a cryptocurrency symbol.

Local OCR principles:

```text
Trust structured request/UI values and prompt/filename hints first.
Use local OCR only for missing image-derived fields.
When metadata remains incomplete but image-shape extraction is usable, continue with image_extracted search.
```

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
  - fills metadata with request field > filename/prompt hint > OCR result precedence
  - maps two or more full date/time ticks to observed candle centers when their spacing agrees with the directly recognized interval. Adjacent visible bodies can extend the detected price panel. The returned range starts at the first candle's open and ends one interval after the last center. Other layouts retain the tick interpolation estimate.
  - excludes cut-off labels from tick interpolation. If one complete date/time remains, a left-clipped month, day and clock on the same row can corroborate it. The intact label width and the fragment's right edge must place it on a different visible candle, and its printed date and clock must agree with that candle's time. Without that evidence a single tick does not establish a range.
```

The server returns `needs_clarification` only when no image is usable or the selected search scope truly requires missing metadata. The extractor internally tracks `symbol`, `interval`, and `date_range`, but public response fields use the following closed set:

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

The aggregate local OCR confidence remains a diagnostic summary across symbol, interval, time ticks, and date range. Field acceptance is evaluated independently. A directly read interval uses the confidence of its matching OCR/visual candidate. When the interval is inferred from date-range duration and candle count, the local extraction records a fit confidence derived from duration error and time-tick confidence; the adapter evaluates that explicit confidence instead of looking for a nonexistent OCR interval candidate. An inferred date range still requires at least two sufficiently confident time ticks. A low aggregate score adds `low_metadata_confidence` but does not discard another field whose own evidence passes the threshold. Hybrid mode routes only the still-missing fields to the OpenAI backend. Local-only mode continues with accepted fields and independently usable image-shape evidence or asks the user for clarification.

When `symbol + interval + date_range` are all present and the source instrument is a supported cryptocurrency, the pipeline proceeds to DB OHLCV lookup. If metadata is incomplete or the source is an external asset such as a stock, successful image-shape extraction continues with `query_source=image_extracted`. Nullable external-catalog `exchange` and `market_type` values remain unresolved rather than being coerced to Binance; Binance fallback is used only for a recognized cryptocurrency symbol identity. The server returns `needs_clarification` only when there is no usable image or when an explicit scope such as `SAME_SYMBOL_ONLY`, `EXACT_TIMEFRAME`, or `SAME_TIME_UNIT` truly requires the missing field.

Date ranges are the one field where approximate inference is allowed. Local interpolation requires at least two usable x-axis date ticks. Date parsing consumes the complete label: a clipped year such as `6-09-03 09:00` must not be reinterpreted as June 9, and an invalid full date must not fall back to a valid substring. When fewer than two usable ticks remain, local OCR leaves the date range unresolved; otherwise it may estimate `visible_start_time` and `visible_end_time`, returning `date_range_is_inferred=true` and `date_range_inference_reason`. An unresolved date range can still use the image-shape path and does not invent a DB lookup period.

For Korean mobile stock charts, selected `일` and `주` tabs map to `1d` and `1w`. The x-axis parser accepts `YY/MM/DD` and `MM/DD`, increments the year when the month order rolls from December to January, and selects the dominant bottom tick row so annotation dates on highs or lows are not mixed into the time axis.

Source-chart metadata is preserved in both `input_pattern.sourceChart` and `search_context.sourceChart`. `sourceChart` includes `assetClass`, `instrumentName`, `symbol`, `exchange`, `interval`, `dateRange`, `instrumentType`, `chartType`, `confidence`, `visibleTimeTicks`, and `dateRangeIsInferred`. The source chart symbol and candidate search symbols are different concepts; a missing source symbol does not block the default `ANY_SYMBOL` search.

When the chart image does not explicitly show a timezone, the default timezone is `OPENAI_METADATA_TIMEZONE`. The default is `Asia/Seoul`. Daily candles shown as `09:00` in mobile Binance-style screenshots are interpreted with this default timezone.


## Image Fallback Shape Extraction

When the full monochrome image supplies only an estimated count, two overlapping crops from the left can establish a lower bound. Each must show at least 24 regular candles. Both measurements must agree on the positions and OHLC levels of the shared candles after discarding the possibly clipped last candle. If the longer crop alone contains more than 1.5 times the estimate, the image fallback requests clarification. A partial prefix cannot supply the full search window.

A landscape color-content crop can cut off the start or end of the price series. The reader compares the full-frame candle spacing and prices against the observed part of the crop and requires several additional wick-bearing bodies. It checks the proposed chart for a vertical pane divider, separated price ranges and discontinuities between adjacent candles. One isolated disputed candle at the join can remain an unobserved interior slot if enough measurements support the rest. An accepted extension reports `wider_price_track` and uses the original image coordinates.

An extension on either side also needs at least three measured close/open pairs on that side. At least half must meet within one pixel. Both sides are checked separately so a continuous run on one side cannot validate a neighboring panel on the other.

On landscape captures the `histogram_price_panel` method can recover prices above a separate volume panel. It checks for a quiet horizontal band, lower bars of varying heights on a shared baseline, and wick-bearing price candles at corresponding horizontal positions above the band. This also works when JPEG color bleed gives the lower bars apparent short wicks. The extractor uses the isolated price panel when the existing sequence is unavailable or includes lower-panel bodies. Up to three adjacent terminal slots on either side can be included when price pixels confirm their bodies. Unobserved interior prices stay missing. A layout crop can also truncate the horizontal price track. The wider panel must agree on candle spacing and on opening and closing pixels across the shared run, with multiple wick-bearing bodies outside the crop. After the price-only edge check, one additional adjacent slot per end can be restored when an aligned volume bar, a price body spanning multiple rows, two projecting wicks, and open/close continuity all support it.

On dense color charts with touching bodies, measured wick columns establish the candle lattice. The detector refines the horizontal positions of the two endpoints below pixel resolution before sampling each candle. This accounts for narrow terminal bodies with only one visible row.

On landscape or near-square price crops, a proposed layout can cut through a steep move. The extractor then checks the full frame for a regular lattice. The `observed_candle_panel` method requires at least 24 visible bodies, at least 90% coverage, multiple attached wicks, and bodies extending outside the proposed region. A common lower baseline disqualifies a volume histogram.

A mostly complete lattice can supply an isolated short body when both edges, its color, and its position match the adjacent candles and only one body fits. At either boundary an additional short body also needs a narrow attached wick. For an image-only query, a complete sequence spanning at least 60% of the region can override a count derived from inferred dates when the two counts differ by more than a factor of two. The extractor emits `low_metadata_confidence`. An explicit date range, a candle-count badge, a tick range aligned to candle centers, or a caller-specified extraction length retains its existing count policy.

For solid-color bodies, the extractor checks the body color in the center and its two neighboring columns. The wick may continue over a lighter volume bar of the same hue. The solid stroke supplies its endpoint, while a lighter thin stem can continue until it widens to a filled block.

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

Price-panel detection resolves the price-panel boundary before candle extraction. On portrait mobile screenshots it first uses repeated long vertical grid lines; colored foreground is the second initial detection method, and `layout_fallback` supplies an initial candidate only when both fail. Within that candidate, cleaned candle-color row activity is checked for a sustained inactive gap with price evidence above and volume evidence below. The first occupied band below the gap is checked for a common bar baseline. A split can also recover a sparse candle sequence that the combined panel obscures. This protects steep price moves in cropped screenshots. A confirmed split is reported as `price_volume_split`. `chart_region_detected` is true only for evidence-backed detection, while `chart_region_fallback_used` records an unrefined layout estimate separately. A fallback can still be usable when direct candle evidence passes the same quality threshold. Separating the volume panel at this stage prevents volume bars from becoming false low-price candles.

Image-shape extraction first looks for repeated same-color body rectangles in the detected price panel. Their centers establish a regular candle lattice before resampling; body width alone does not establish candle count. The detector uses supported red/green and red/blue palettes, bounded per-slot candidates, and continuity between observed candle extents to reject detached labels and overlays. Wick endpoints must connect to the same-color stem at that candle's center, with at most a one-pixel interruption. Body bounds always remain inside the measured high/low bounds. Candidate selection does not smooth observed price moves.

On the colored body lattice, candle colors can follow a reversed convention. The reader exchanges open and close only when both colors are measured on at least 16 bodies three pixels tall or taller. Within every visible run containing a non-doji candle, all reversed close/open links must meet within two pixels. At least two links in each such run, and at least half as many links as measured bodies overall, must also contradict the original convention by five pixels or more between two substantial bodies. Gaps separate the runs. This preserves the measured high, low and time of each candle.

When an independently detected volume panel reveals additional price candles, one adjacent pair outside the shared crop can disagree by more than five pixels in both directions. The reader may leave both slots unmeasured if all remaining runs support reversal and their shared candles agree with the original crop. The confirmed time span stays intact.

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
