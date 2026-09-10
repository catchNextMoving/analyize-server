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

검색은 pgvector L2 distance를 기본으로 한다.

```sql
embedding <-> query_embedding
```

원본 캔들 테이블과 고정 구간 feature table은 별도 조회 원본이다. PostgreSQL 어댑터는 지원 window size로 테이블을 선택하고 interval·필터를 적용한다. 재정렬에는 완전한 캔들 구간을 사용한다. 인덱스 생성과 후보 데이터 생성은 배포·데이터 준비 작업이며 요청 중 수행하는 쓰기가 아니다.

[postgres.py](../../../../../app/similarity_search/adapters/postgres.py)

[영문 문서](../../../../eng/search-engine/similarity_search/code/RETRIEVAL.md)
