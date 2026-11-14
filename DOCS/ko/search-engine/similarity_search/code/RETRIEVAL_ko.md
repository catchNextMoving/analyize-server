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

V2의 두 lane 모두 limit 전에 저장된 `catalog.asset_class`, `catalog.instrument_type`, `catalog.product_form` 컬럼을 직접 비교한다. Listing 메타데이터도 JSON 변환이나 거래소·market type 추정 없이 catalog 컬럼에서 읽는다. [저장 분류 계약](../../market_data/POLICY_ko.md)과 catalog 사전 점검은 V1과 V2에 동일하게 적용한다.

V2 SQL의 성능 계약은 크기가 제한된 `price_candidates` 단계를 materialize하는 것이다. `feature_version`, `interval_code`, market type, symbol 포함·제외, 시간 범위, 짧은 interval 허용 market 조건은 `price_feature` alias에 직접 적용한다. 같은 단계에서 fixed feature row를 전체 key로 조인하고 catalog도 조인해, sidecar에 복제하지 않은 거래량 요약과 asset, instrument, product 분류까지 가격 vector lane limit 전에 모두 필터링한다. 정렬은 계속 `price_feature.price_embedding <-> query`를 사용하므로 interval partition pruning과 HNSW ANN 순서를 유지하면서 sidecar를 작게 유지한다. 바깥 쿼리는 이미 제한된 후보를 투영하고 결정론적으로 정렬하기만 한다.

ANN 모드의 가격 lane은 가격 sidecar에서, 구조 lane은 fixed-feature table에서 시작한다. 반대쪽 table의 대응 행은 전체 key를 사용하는 상관 `LATERAL` 조회로 찾는다. `OFFSET 0`은 PostgreSQL이 이 조회를 최근접 정렬 전 전체 table의 hash join으로 펼치지 않게 하여 각 lane의 HNSW index 사용을 가능하게 한다. 대응 행 확인과 모든 필터는 여전히 lane limit 전에 적용하며 대응 행이 없는 후보는 후보 예산을 소모하지 않는다. Exact 모드는 기존 일반 조인과 전체 거리 정렬을 유지한다.

V2는 인접 길이마다 가격 sidecar lane과 기존 4채널 fixed feature lane을 함께 조회한다. 전체 overfetch 예산을 제한하고 lane 내부 순위로 후보를 합친다. 각 seed는 window stride 절반의 주변 캔들을 한 번에 읽고 원래 시작점과 조건을 통과한 최적의 인접 시작점을 유지한다. 동점이면 이동량이 작은 시작점을 우선한다. 이동한 구간은 seed embedding을 재사용하지 않고 4채널 feature와 요약 통계를 다시 계산한다. 누락 캔들을 건너뛰거나 진행 중 캔들을 포함하지 않으며 원본 제외를 포함한 모든 필터를 보정 후 다시 적용한다.

최종 중복 제거는 후보 조회 거리 대신 최종 유사도 점수로 선택한다. 같은 거래소·기초 코인 쌍·interval에서 짧은 구간의 50%를 넘게 겹치면 현물·선물 중 낮은 점수의 결과를 제외한다. 비가상자산은 listing 식별자를 유지한다. 입력 원본 제외는 더 엄격하게 알려진 원본 기간과 조금이라도 겹치면 후보 lane limit 전에 제외한다.

원본 캔들 테이블, 고정 구간 feature table, V2 sidecar는 별도 조회 원본이다. 재정렬에는 완전한 캔들 구간을 사용한다. Python 서버는 sidecar table이나 HNSW index를 생성·활성화하지 않는다. 지원 단위 56개의 schema는 backend V52가 만들고 백필·인덱스 생성·검증은 별도 DB 운영 도구가 수행한다. V40은 범용 엔진 registry만 소유한다.

V1 구현: [postgres.py](../../../../../app/similarity_search/adapters/postgres.py) · V2: [postgres_v2.py](../../../../../app/similarity_search/adapters/postgres_v2.py) · V2 SQL: [postgres_v2_query.py](../../../../../app/similarity_search/adapters/postgres_v2_query.py)

[공통 읽기 재시도 경계](../../code/RUNTIME_ko.md)

[영문 문서](../../../../eng/search-engine/similarity_search/code/RETRIEVAL.md)
