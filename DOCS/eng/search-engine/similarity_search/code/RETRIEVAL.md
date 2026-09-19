# Candidate Retrieval Implementation

[Filtering and ranking policy](../POLICY.md)

`fixed_window` uses separate tables per window size.

```text
window_size 12 -> chart_window_feature_fixed_12
window_size 24 -> chart_window_feature_fixed_24
window_size 48 -> chart_window_feature_fixed_48
window_size 72 -> chart_window_feature_fixed_72
window_size 96 -> chart_window_feature_fixed_96
window_size 120 -> chart_window_feature_fixed_120
window_size 144 -> chart_window_feature_fixed_144
```

V1 uses pgvector L2 distance on the existing four-channel embedding.

```sql
embedding <-> query_embedding
```

V2 keeps those tables and their `chart-window-v1` rows unchanged. It selects up to three nearby supported window sizes from the automatically chosen initial size, searches `chart_window_price_feature_v2_{window_size}.price_embedding`, and joins `chart_window_feature_fixed_{window_size}` on the complete key below.

```text
market_symbol_id + interval_code + window_start_time + feature_version
```

The joined fixed row supplies the original four-channel `embedding` and summary statistics for reranking. Lane results are fused by within-lane rank because L2 distances from different dimensions are not comparable.

The V2 SQL performance contract materializes a bounded `price_candidates` stage. `feature_version`, `interval_code`, market type, symbol inclusion/exclusion, time range, and the short-interval market guard are applied directly to the `price_feature` alias. The same stage joins the fixed feature row on the complete key and joins the catalog so that non-replicated volume summaries and asset, instrument, and product classifications are also filtered before the price-vector lane limit. Its ordering remains `price_feature.price_embedding <-> query`, preserving interval partition pruning and HNSW-based ANN ordering while keeping the sidecar small. The outer query only projects and deterministically orders the already bounded candidates.

Raw candle tables, fixed-window feature tables, and V2 sidecars are separate read sources. Ranking uses complete candle windows. The Python server neither creates sidecar tables nor creates or enables HNSW indexes; backend migration V40 and the separate operations command own schema and index preparation.

[postgres.py](../../../../../app/similarity_search/adapters/postgres.py)

[Korean counterpart](../../../../ko/search-engine/similarity_search/code/RETRIEVAL_ko.md)
