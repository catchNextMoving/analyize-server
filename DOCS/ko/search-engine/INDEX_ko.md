# 검색엔진 문서 안내

처음에는 서비스 범위와 파이프라인을 읽는다. 정책 변경은 소유 기능에서, 구현 구조는 code 문서에서, 프로젝트 간 계약은 integration 문서에서 찾는다.

| 문서 | 목적 |
| --- | --- |
| [OVERVIEW](OVERVIEW_ko.md) | 서비스 범위 |
| [PIPELINE](PIPELINE_ko.md) | 전체 처리 순서 |
| [chart_interpretation/POLICY](chart_interpretation/POLICY_ko.md) | 이미지 검증·메타데이터/OCR·형상 근거 |
| [chart_interpretation/code/LOCAL_VERIFICATION](chart_interpretation/code/LOCAL_VERIFICATION_ko.md) | 수동 이미지·제공자 smoke test |
| [search_intent/POLICY](search_intent/POLICY_ko.md) | 지원 표현·병합 규칙·등급 동작 |
| [search_intent/code/ADAPTERS](search_intent/code/ADAPTERS_ko.md) | 의도 해석 제공자 구현 |
| [query_preparation/POLICY](query_preparation/POLICY_ko.md) | DB/이미지 선택·coverage·꼬리 보완·표시 투영 |
| [candle_features/POLICY](candle_features/POLICY_ko.md) | 공유 특징 채널·구간 크기·버전 |
| [similarity_search/POLICY](similarity_search/POLICY_ko.md) | 후보 유효성·필터·재정렬 |
| [similarity_search/code/RETRIEVAL](similarity_search/code/RETRIEVAL_ko.md) | feature table 선택·PostgreSQL 조회 |
| [market_data/POLICY](market_data/POLICY_ko.md) | catalog 식별자·지원 데이터 |
| [application/POLICY](application/POLICY_ko.md) | 체크포인트·재시도·수락 등급 결합 |
| [application/code/IDEMPOTENCY](application/code/IDEMPOTENCY_ko.md) | Redis 키·실행 토큰·장애 시 한계 |
| [application/integration/API_CONTRACT](application/integration/API_CONTRACT_ko.md) | HTTP payload·상태·오류 코드 |
| [application/integration/SPRING_INTEGRATION](application/integration/SPRING_INTEGRATION_ko.md) | 프로젝트 간 소유권·인계 요구사항 |
| [application/integration/PROGRESSIVE_ENDPOINTS](application/integration/PROGRESSIVE_ENDPOINTS_ko.md) | Spring 단계별 호출·체크포인트 예시 |
| [code/CODE_STRUCTURE](code/CODE_STRUCTURE_ko.md) | 패키지 구성·의존 방향·클래스 책임 |
| [code/RUNTIME](code/RUNTIME_ko.md) | 공유 풀·SDK 클라이언트·실행 코드 |
| [operations/CONFIGURATION](operations/CONFIGURATION_ko.md) | 환경 설정·실행 한도 |
| [operations/SERVER_OPERATIONS](operations/SERVER_OPERATIONS_ko.md) | 시작·중지·재시작·문제 해결 |
| [operations/CENTRAL_DEPLOYMENT](operations/CENTRAL_DEPLOYMENT_ko.md) | 중앙 배포 연동 계약 |
| [operations/RESPONSE_MEASUREMENTS](operations/RESPONSE_MEASUREMENTS_ko.md) | 날짜가 명시된 fixture 응답 크기 관찰 |
| [monitoring/CONFIGURATION](monitoring/CONFIGURATION_ko.md) | 메트릭·로그 활성화·프로세스 구성 |
| [monitoring/integration/MAIN_SERVER_INTEGRATION](monitoring/integration/MAIN_SERVER_INTEGRATION_ko.md) | 수집 스키마·공유 모니터링 연동 |
| [ROADMAP](ROADMAP_ko.md) | 미완료 작업·유보 범위 |

## 문서 소유 기준

- `POLICY`: 한 기능이 소유한 현재 결정·입출력·실패 의미.
- `code`: 패키지·클래스 의존 관계, 어댑터와 구현 방식.
- `integration`: 다른 프로젝트와 맞춰야 할 필드·보장·행동. 내부 SQL·Redis 배치·로컬 측정은 별도 문서에 둔다.
- `operations`: 설정·배포·실행 안내·날짜가 있는 측정 기록.
- 실제 내용이 있을 때만 하위 폴더를 추가한다. 여러 기능에 걸친 내용은 application 또는 공통 code에서 소유한다. 파이프라인은 임계값·스키마를 복제하지 않고 정책으로 연결한다.
- 영문·한글 트리를 대칭으로 유지하며 이동 시 양쪽 문서와 링크를 함께 수정한다. 과거 설계와 검수 기록은 이력 근거이며 현행 정책이 아니다.

[릴리스 절차](../RELEASE_PROCESS_ko.md) · [리팩터링 검수 기록](../refactoring/FULL_CODEBASE_REFACTORING_ko.md) · [과거 MVP 설계](../refactoring/archive/MVP_DESIGN_ko.md)

[영문 문서](../../eng/search-engine/INDEX.md)
