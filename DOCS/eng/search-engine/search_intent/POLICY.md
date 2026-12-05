# Search Intent Policy

[Documentation map](../INDEX.md) · [End-to-end flow](../PIPELINE.md)

## Natural Language Search Intent Resolution

After chart metadata extraction, and before missing-field handling or DB lookup, the server interprets natural-language search intent.

Inputs:

```text
prompt_text
UI/search settings
Spring API context
chart metadata extraction result
```

Outputs:

```text
metadata_overrides
  symbol
  interval
  date_range

filters
  market_types
  timeframe_mode
  symbol_mode
  asset_scope
  instrument_type_scope
  product_form_scope
  exclude_symbols
  start_time_from
  end_time_to
  min_avg_quote_volume
  min_max_quote_volume
  min_total_quote_volume
  min_volume_spike_ratio

rerank_weights
  price_shape
  candle_shape
  wick
  volume_pattern
  volatility

unsupported_conditions
confidence
```

[Resolver implementations and provider boundary](code/ADAPTERS.md)

Merge precedence:

```text
explicit request/UI values
-> natural-language intent result
-> server defaults
```

OpenAI output is never used directly as a search execution plan. Only values that pass the server's schema, enum, and range validation are merged into `AnalysisSearchRequest.search_options` and metadata.

When confidence is low, the server does not apply the interpreted values and returns a `low_search_intent_confidence` warning. Unsupported conditions are returned as `unsupported_search_intent` warnings. If the OpenAI call fails, the server keeps the heuristic result and adds `search_intent_interpretation_failed`.

### Account-tier natural-language policy

All search request bodies accept top-level `account_tier: "FREE" | "PAID"`, including the multipart `request` JSON for `/searches` and `/searches/input-pattern`, JSON `/analysis/search`, and JSON `/searches/results`. Omission means `FREE`; explicit null, lowercase, and other values are rejected by request validation. Tier is supplied by trusted Spring orchestration, never inferred from prompt text, provider output, or search options.

`FREE` always uses local metadata/intent processing, even if OpenAI adapters are configured. A prompt outside basic local expression coverage returns one `account_tier_restricted` warning: “무료 계정에서는 복잡한 자연어 검색 조건을 이용할 수 없어 해당 조건은 검색에 반영되지 않았습니다.” This warning does not stop search: ordinary chart-shape results are returned when required inputs are present. Simple metadata hints remain available; mixed complex prompts do not override any requested filters or weights. Explicit `search_options` remain effective.

`PAID` permits configured external AI and advanced interpretation; it does not require a call or enable a disabled backend. With a local-only backend, uncovered conditions return `search_intent_interpretation_failed` with an inactive-feature message. Provider failure and low confidence use their respective warning codes. Successful advanced interpretation replaces the provisional local warning. Conditions that cannot be expressed by the execution schema still use `unsupported_search_intent`; paid access does not create arbitrary indicator/sequence filters. Qualitative thresholds and unsupported positional filters must not be guessed.

Local expression coverage is deterministic, not semantic understanding. Unregistered simple wording may produce a restriction warning; combinations of recognized words can also escape detection. Supported expressions include symbol, candle interval, a valid ISO date pair, existing market/exclusion/shape-emphasis hints, and ordinary search-request wording.

When a prompt explicitly lists spot and futures together, both markets participate in candidate ranking. An explicit nonempty `market_types` request filter takes precedence. Conflicting market restrictions and free-text market exclusions use the unsupported-condition warning.

A ticker named only in a candidate exclusion supplies no source-symbol hint. A trailing exclusion applies to each explicit pair in a coordinated list such as `BTCUSDT와 ETHUSDT 제외`. A separate source mention, filename, OCR reading or structured source field can still identify the same instrument. Explicit USDT pairs can have a single-letter base or contain digits, including `WUSDT`, `1INCHUSDT` and `LUNA2USDT`. The same pair can appear in a source label or a candidate exclusion. A numeric USDT amount supplies no ticker hint.

Integrated responses and `/input-pattern` return input warnings. Spring persists them alongside its checkpoint and retains them in final results and subsequent reads. `/results` has no original prompt and does not regenerate input warnings. Response DTOs, `search_context`, and the effective-options hash formula remain unchanged; account tier is not a search option.

[Korean counterpart](../../../ko/search-engine/search_intent/POLICY_ko.md)
