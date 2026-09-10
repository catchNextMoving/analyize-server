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

Search defaults to pgvector L2 distance.

```sql
embedding <-> query_embedding
```

Raw candle tables and fixed-window feature tables are separate read sources. The PostgreSQL adapter selects the table from supported window size and applies the resolved interval/filter set. Ranking uses complete candle windows. Index creation and corpus generation are deployment/data-preparation concerns, not request-time writes.

[postgres.py](../../../../../app/similarity_search/adapters/postgres.py)

[Korean counterpart](../../../../ko/search-engine/similarity_search/code/RETRIEVAL_ko.md)
