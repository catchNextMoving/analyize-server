# 후보 조회 구현

[필터와 랭킹 정책](../POLICY_ko.md)

`fixed_window`에서는 window size별 table을 분리한다.

```text
window_size 12 -> chart_window_feature_fixed_12
window_size 24 -> chart_window_feature_fixed_24
window_size 48 -> chart_window_feature_fixed_48
window_size 72 -> chart_window_feature_fixed_72
window_size 96 -> chart_window_feature_fixed_96
window_size 120 -> chart_window_feature_fixed_120
window_size 144 -> chart_window_feature_fixed_144
```

V1은 기존 4채널 embedding에 pgvector L2 distance를 사용한다.

```sql
embedding <-> query_embedding
```

V2도 기존 table과 `chart-window-v1` row를 그대로 유지한다. 자동 선택한 초기 window size를 기준으로 최대 3개의 인접 지원 크기를 선택하고 `chart_window_price_feature_v2_{window_size}.price_embedding`을 검색한 뒤 아래 전체 key로 `chart_window_feature_fixed_{window_size}`와 조인한다.

```text
market_symbol_id + interval_code + window_start_time + feature_version
```

조인한 fixed row에서 원래 4채널 `embedding`과 요약 통계를 읽어 reranking에 사용한다. 차원이 다른 L2 distance는 직접 비교할 수 없으므로 lane 내부 순위로 결과를 합친다.

V2 SQL의 성능 계약은 크기가 제한된 `price_candidates` 단계를 materialize하는 것이다. `feature_version`, `interval_code`, market type, symbol 포함·제외, 시간 범위, 짧은 interval 허용 market 조건은 `price_feature` alias에 직접 적용한다. 같은 단계에서 fixed feature row를 전체 key로 조인하고 catalog도 조인해, sidecar에 복제하지 않은 거래량 요약과 asset, instrument, product 분류까지 가격 vector lane limit 전에 모두 필터링한다. 정렬은 계속 `price_feature.price_embedding <-> query`를 사용하므로 interval partition pruning과 HNSW ANN 순서를 유지하면서 sidecar를 작게 유지한다. 바깥 쿼리는 이미 제한된 후보를 투영하고 결정론적으로 정렬하기만 한다.

원본 캔들 테이블, 고정 구간 feature table, V2 sidecar는 별도 조회 원본이다. 재정렬에는 완전한 캔들 구간을 사용한다. Python 서버는 sidecar table을 만들거나 HNSW index를 생성·활성화하지 않는다. Schema와 index 준비는 backend V40 migration 및 별도 운영 명령의 책임이다.

[postgres.py](../../../../../app/similarity_search/adapters/postgres.py)

[영문 문서](../../../../eng/search-engine/similarity_search/code/RETRIEVAL.md)
