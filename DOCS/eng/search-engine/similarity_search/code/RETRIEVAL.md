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

Both V2 lanes compare the stored `catalog.asset_class`, `catalog.instrument_type`, and `catalog.product_form` columns directly before their limit. Listing metadata is projected from catalog columns without JSON conversion or exchange/market-type inference. The [stored classification contract](../../market_data/POLICY.md#stored-classification-contract) and catalog audit apply to V1 and V2 alike.

The V2 SQL performance contract materializes a bounded `price_candidates` stage. `feature_version`, `interval_code`, market type, symbol inclusion/exclusion, time range, and the short-interval market guard are applied directly to the `price_feature` alias. The same stage joins the fixed feature row on the complete key and joins the catalog so that non-replicated volume summaries and asset, instrument, and product classifications are also filtered before the price-vector lane limit. Its ordering remains `price_feature.price_embedding <-> query`, preserving interval partition pruning and HNSW-based ANN ordering while keeping the sidecar small. The outer query only projects and deterministically orders the already bounded candidates.

In ANN mode, the price lane starts from the price sidecar and the structure lane starts from the fixed-feature table. Each uses a correlated `LATERAL` lookup on the complete key for the other table. `OFFSET 0` prevents PostgreSQL from flattening that lookup into a full-table hash join before nearest-neighbor ordering, allowing each lane to use its own HNSW index. Matching-row checks and every filter still precede the lane limit; missing counterparts do not consume the candidate budget. Exact mode retains the ordinary join and exhaustive distance ordering.

V2 retrieves both a price sidecar lane and a four-channel fixed-feature lane for each nearby length. The shared overfetch budget remains bounded and lanes are fused by rank. Each seed loads a bounded candle halo of half its window stride and retains the original plus its best valid nearby start (ties favor smaller displacement). Shifted windows rebuild all four feature channels and summary statistics rather than reusing the seed embedding. Missing bars are never bridged and unclosed bars are excluded. All filters, including source overlap exclusion across spot/futures and verified aliases, are reapplied after refinement.

Final diversity selection uses the completed similarity score, not the retrieval distance. More than 50% overlap relative to the shorter window suppresses the lower-scoring sibling across crypto spot/futures; noncrypto listings retain their listing identity. Source exclusion is stricter: any overlap with a known input range is excluded before the candidate lane limit.

Raw candle tables, fixed-window feature tables, and V2 sidecars are separate read sources. Ranking uses complete candle windows. The Python server neither creates sidecar tables nor creates or enables HNSW indexes. Backend V52 owns the supported 56-unit schema; the separate database operator tool owns backfill, index creation and validation. V40 owns only the generic engine registry.

V1: [postgres.py](../../../../../app/similarity_search/adapters/postgres.py) · V2: [postgres_v2.py](../../../../../app/similarity_search/adapters/postgres_v2.py) · V2 SQL: [postgres_v2_query.py](../../../../../app/similarity_search/adapters/postgres_v2_query.py)

[Shared read retry boundary](../../code/RUNTIME.md)

[Korean counterpart](../../../../ko/search-engine/similarity_search/code/RETRIEVAL_ko.md)
