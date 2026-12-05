# Candidate Search and Ranking Policy

[Documentation map](../INDEX.md) · [End-to-end flow](../PIPELINE.md)

## Primary Candidate Search

A DB-backed V2 search with an open candidate start date can verify the diverse top results against all eligible native windows when the raw history and unresolved bounds fit the retrieval budget. Its score, tie order, overlap, and eligibility rules are the same across the integrated and progressive APIs. Broader searches can still return approximate results.

[Feature-table routing and retrieval implementation](code/RETRIEVAL.md)

If feature tables are not available yet, the server returns `not_found` with a `feature_table_not_found` warning instead of crashing.

V1 feature rows are read in deterministic ranked pages. Only candidates backed by the exact `window_size` of contiguous DB candles count toward the `top_k * 10` valid-candidate target. When an incomplete window is excluded, the repository continues with the next page until the target is filled or the ranked feature rows are exhausted.

V2 searches the price sidecar and the fixed four-channel feature index separately. Both lanes require matching rows in both tables. A missing or incompatible sidecar schema is an explicit `candidate_search_failed` readiness failure; the server does not fall back to V1 for a V2 request.

If the request deadline expires while scoring candidates, both API flows return `failed` with the `ranking_failed` warning. Diagnostics record `deadline_exhausted` at the reranking stage.

For price-dominant V2 searches, native price traces can supply additional candidates. DB candles provide open, high, low and close. An image with a completely measured candle lattice supplies four pixel-derived price traces on the same vertical axis. Other image features supply the extracted close curve. Final ranking still applies the request weights and overlap policy.

For V2 image input with gaps, measured OHLC samples keep their positions on the time axis. Candidates are compared at those positions and across eight time regions. When all OHLC slots of the query window are measured, half the price-shape component compares visible OHLC geometry and turning points. The geometry uses normalized paths sampled at 96 positions and native highs and lows across eight time regions, so a short wick between samples can affect the score. Broad retrieval can still score a subset of all eligible windows.

Currently supported metadata filters:

```text
exclude_symbols
market_types
timeframe_mode
symbol_mode
asset_scope
instrument_type_scope
product_form_scope
start_time_from
end_time_to
min_avg_quote_volume
min_max_quote_volume
min_total_quote_volume
min_volume_spike_ratio
```

Primary candidate search uses feature-table metadata to apply volume and quote-volume filters. The `quote_volume` unit is the market quote asset. V2 uses the distribution of traded value over time in candidate selection and in the final `volume_pattern` score.

Search-scope filters are applied as candidate restrictions.

```text
symbol_mode = SAME_SYMBOL_ONLY
-> search only candidates with the query symbol

timeframe_mode = EXACT_TIMEFRAME
-> search only candidates with the query interval

timeframe_mode = SAME_TIME_UNIT
-> search only candidates in the same time unit as the query interval

asset_scope = SAME_ASSET_CLASS
-> search only candidates in the query asset class

instrument_type_scope = SAME_INSTRUMENT_TYPE
-> search only candidates with the same exact type, such as common_stock or spot_pair

product_form_scope = SAME_PRODUCT_FORM
-> search only candidates in the same cash/derivative family
```

If metadata required by the selected scope is missing, the server does not widen to an unrestricted search and returns `needs_clarification`. This rule does not apply to the default `ANY_*` scopes. Asset class, exact instrument type, and cash/derivative product form are independent filters.

For integrated search and progressive `/input-pattern`, this required-scope check runs immediately after metadata, intent, and catalog resolution and before DB candle reads or image-feature extraction. Metadata interpretation remains first because image, prompt, filename, and catalog evidence can supply the required values. Progressive `/results` validates persisted scope before reconstructing the feature or executing search.


## Second-Stage Reranking

The server fetches source candles for candidates and reranks them.

Default score components:

```text
price_shape
candle_shape
wick
volume_pattern
volatility
```

V1 default weights remain `0.30 / 0.30 / 0.20 / 0.15 / 0.05` in the order above. V2 defaults are `0.82 / 0.07 / 0.07 / 0.02 / 0.02`. Caller-supplied fields, including zero, are preserved. V2 uses bounded price-shape alignment and treats the remaining channels as supporting evidence. After final scoring, overlapping results for the same crypto exchange, underlying pair and interval are grouped across spot/futures markets; only the highest-scoring representative remains when overlap exceeds half of the shorter window. Separate historical events remain eligible. On Binance, the 1000-unit USDT perpetuals for BONK, FLOKI, LUNC, PEPE, SHIB and XEC share the spot asset identity for source-range exclusion and overlapping-result grouping. The alias list follows the underlying spot symbols in the [Binance futures index constituents](https://fapi.binance.com/fapi/v1/constituents?symbol=1000BONKUSDT). Other symbols retain their numeric prefixes.

V2 excludes candidates with any overlap with the identified input chart at the same exchange, underlying pair and interval, across spot/futures markets. This is derived internally from the persisted source identity and date range in both integrated and progressive flows, before SQL lane limits and again after start refinement. DB, image-tail and image-extracted inputs with a known range participate; a missing identity/range cannot support source exclusion. Public effective options and their hash are unchanged.

### Native-length V2 alignment

V2 DTW consumes each feature's full price channel. All currently supported windows (`12, 24, 48, 72, 96, 120, 144`) and every pair of those lengths use their own samples; there is no fixed 96-point intermediate representation. For example, a 72-point query and a 120-point candidate are compared on a rectangular 120-by-72 grid. Candidate retrieval still uses its existing length-specific vectors and tables.

Endpoints and chronological order are fixed. The time band follows the diagonal scaled between the two lengths. Its radius in the shorter series is `floor((min(n, m) - 1) * band_fraction)`; a half-column minimum permits the discrete staircase needed for unequal lengths. At the default `0.1`, equal-length 48- and 72-point inputs allow four and seven positions of displacement respectively. Warping beyond that band is unavailable; prices and turning order are never rewritten.

Each extra horizontal/vertical move pays `warp_penalty`. Unequal lengths necessarily require `abs(n - m)` such moves, so that baseline penalty is subtracted before dividing accumulated cost by `max(n, m)` and taking the square root. Thus equal flat prices match at zero distance across lengths, and a constant price offset keeps the same RMS scale. Only two rows are stored, using memory proportional to the shorter series. Worst-case work remains proportional to the product of the lengths.

V2 price similarity combines bounded DTW (20%), equal-time close RMS (10%), shared-axis OHLC RMS (60%), and signed changes across 12 price samples (10%). The OHLC comparison uses one normalized log-price axis per chart for all four traces. With image or hybrid input, close RMS receives the OHLC share. Non-DTW series comparisons interpolate the shorter series to the longer length. Small directional changes incur proportionally small penalties. During V2 candidate loading, candles with a nonpositive duration are skipped and incomplete windows are discarded.

`db_ohlcv` query source:

```text
price_shape + candle_shape + wick + volume_pattern + volatility
```

For V2 database queries, the turnover component starts from the similarity of normalized log quote volumes. Each window's cumulative share of raw quote turnover is sampled at 65 equally spaced boundaries. The score subtracts 0.45 times the area between these curves. When price, body or wick also carries weight, it subtracts up to 0.25 times the normalized OHLC difference at 64 positions, weighted by the two windows' mean turnover shares. The latter coefficient is scaled by the smaller of 1 and the ratio of total price/body/wick weight to turnover weight. The component has a floor of zero. A fully inactive window scores zero against a traded window. An unavailable quote amount makes the component unavailable under the existing weight normalization.

`image_extracted` query source:

```text
price_shape + candle_shape + wick
```

`db_ohlcv_with_image_tail` query source:

```text
DB OHLCV feature + recent tail structure extracted from the image
price_shape + candle_shape + wick
```

For image fallback or image tail patching, `volume_pattern` and `volatility` weights are zero because those values are not reliable end to end.

[Korean counterpart](../../../ko/search-engine/similarity_search/POLICY_ko.md)
