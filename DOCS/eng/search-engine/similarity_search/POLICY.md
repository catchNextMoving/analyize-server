# Candidate Search and Ranking Policy

[Documentation map](../INDEX.md) · [End-to-end flow](../PIPELINE.md)

## Primary Candidate Search

[Feature-table routing and retrieval implementation](code/RETRIEVAL.md)

If feature tables are not available yet, the server returns `not_found` with a `feature_table_not_found` warning instead of crashing.

V1 feature rows are read in deterministic ranked pages. Only candidates backed by the exact `window_size` of contiguous DB candles count toward the `top_k * 10` valid-candidate target. When an incomplete window is excluded, the repository continues with the next page until the target is filled or the ranked feature rows are exhausted.

V2 retrieves price-shape candidates only from the prepared sidecar and then joins the immutable V1 four-channel feature row. A missing or incompatible sidecar schema is an explicit `candidate_search_failed` readiness failure; the server does not fall back to V1 for a V2 request.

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

Volume/quote-volume hard filters are applied during primary candidate search from feature-table metadata columns. `quote_volume` is denominated in the market quote asset. Temporal volume-shape similarity is handled in second-stage reranking through `volume_pattern`.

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

V1 default weights remain `0.30 / 0.30 / 0.20 / 0.15 / 0.05` in the order above. V2 defaults are `0.65 / 0.15 / 0.10 / 0.05 / 0.05`. Caller-supplied fields, including zero, are preserved. V2 uses bounded price-shape alignment, treats the remaining channels as supporting evidence, and deterministically removes results from the same listing and interval when they overlap more than half of the shorter window.

`db_ohlcv` query source:

```text
price_shape + candle_shape + wick + volume_pattern + volatility
```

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
