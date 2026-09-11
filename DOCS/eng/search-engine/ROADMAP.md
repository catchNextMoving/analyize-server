# Search Engine Roadmap

Settled policies and contracts live in feature documents. This page contains remaining work and deferred scope.

[Current documents](INDEX.md)

## Remaining Work

Measure unnecessary local-intent warnings against representative Korean/English requests before expanding supported expressions.

1. Generate and verify fixed-window feature tables against representative live market data.
2. Measure response size, latency, candidate exclusion/backfill frequency, and search quality with production-like datasets.
3. Expand local image admission/OCR/shape regression coverage for additional exchanges, light themes, low-resolution and cropped layouts, and representative non-chart photos/documents; measure false admission and valid-chart replacement rates before production rollout.
4. Build ranking-quality regression datasets for price, candle, wick, volume, and volatility behavior.
5. Define explicit migration policy for future feature, context-schema, ranking, and market-data versions.
6. Introduce a durable job flow only if production image/provider/search latency can no longer fit the synchronous 60-second budget.

7. Connect and verify shared-stack metrics/logs in the target environment; then add Spring/Python distributed tracing, data freshness, event-loop/DB-pool saturation and measured production alert thresholds.


## Deferred Scope

- `MULTI_SCALE` feature tables and API profile
- New distance metrics beyond the currently enabled L2 contract
- Direct mutation of Spring-owned user, billing, chat, attachment, or final-result state
- Paid provider calls from automated tests


## Quality acceptance still to measure

Evaluate reranking against labeled real candidates and measure unrelated matches. Expand image-layout/color/theme fixtures and measure valid-image rejection and false admission. After feature generation, verify representative BTCUSDT 1h and GUAUSDT 1d queries, market filters, distance ordering and volume behavior. These are future acceptance tasks, not measured production guarantees.

[Korean counterpart](../../ko/search-engine/ROADMAP_ko.md)
