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

Prefer authoritative DB candles when metadata and coverage allow. Patch usable DB tails from image structure; otherwise use image fallback where allowed. Insufficient image quality requests clarification; failed tail patching stops with not_found. [Detailed rules](query_pattern/POLICY.md)

## 4. Fixed-window encoding

Select a supported window length, normalize and resample four feature channels. Display points and full search features share the source but serve different purposes. [Detailed rules](patterns/POLICY.md)

## 5. Candidate search and reranking

Read filtered L2 candidates, exclude incomplete candle windows and backfill the candidate target. Rerank using source-appropriate score components and return at most top_k results. [Detailed rules](similarity_search/POLICY.md)

## 6. Responses and progressive continuation

Integrated search executes the whole flow. Progressive input-pattern stops after preparation and returns a checkpoint; results validates the persisted checkpoint and continues with search. Empty candidates are distinct from dependency failure. Spring owns user-visible persistence and presentation. [Detailed rules](application/POLICY.md)

## Observation

Stage durations and handled outcomes are recorded separately; nested stage times are not additive. Monitoring does not change response/checkpoint payloads. [Monitoring setup](monitoring/CONFIGURATION.md)

[Korean counterpart](../../ko/search-engine/PIPELINE_ko.md)
