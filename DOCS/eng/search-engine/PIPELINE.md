# Search Engine Processing Pipeline

This page follows input through results. Detailed rules, code structure and integration payloads are owned by the linked documents.

[Documentation map](INDEX.md)

```text
input -> admission -> metadata/intent -> source -> features -> candidates -> ranking -> response
```

## 1. Input admission

Validate request shape and image limits. Supplied images must pass local candle evidence checks before OCR, intent or market reads. Rejections return explicit clarification/failure states. [Detailed rules](chart_interpretation/POLICY.md)

## 2. Metadata and intent

Resolve chart identity/time information and supported prompt conditions. Respect accepted account tier and preserve explicit options when conditions cannot be applied. [Detailed rules](search_intent/POLICY.md)

## 3. Source selection and pattern preparation

Prefer authoritative DB candles when metadata and coverage allow. Patch usable DB tails from image structure; otherwise use image fallback where allowed. Insufficient image quality requests clarification; failed tail patching stops with not_found. [Detailed rules](query_preparation/POLICY.md)

## 4. Fixed-window encoding

Select a supported window length, normalize and resample four feature channels. Display points and full search features share the source but serve different purposes. [Detailed rules](candle_features/POLICY.md)

## 5. Candidate search and reranking

Route each request by top-level `search_pipeline_version`; omission means `v1`. V1 reads the existing four-channel fixed feature embedding. V2 uses a price-only sidecar ANN lookup, joins the matching fixed feature row, applies price-shape-first reranking and suppresses highly overlapping results. Both routes return at most `top_k` results. [Detailed rules](similarity_search/POLICY.md)

## 6. Responses and progressive continuation

Integrated search executes the whole flow. Progressive input-pattern stores the selected pipeline version in `search_context`; results requires its top-level version to match that checkpoint before continuing. Empty candidates are distinct from dependency failure. Spring owns user-visible persistence and presentation. [Detailed rules](application/POLICY.md)

## Observation

Stage durations and handled outcomes are recorded separately; nested stage times are not additive. Monitoring does not change response/checkpoint payloads. [Monitoring setup](monitoring/CONFIGURATION.md)

[Korean counterpart](../../ko/search-engine/PIPELINE_ko.md)
