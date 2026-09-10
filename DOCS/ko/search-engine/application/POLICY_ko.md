# 체크포인트와 재시도 정책

[문서 안내](../INDEX_ko.md) · [전체 처리 흐름](../PIPELINE_ko.md)

## 체크포인트 수명 주기

`/input-pattern`은 `input_pattern`, 자체 완결 JSON인 `search_context`, `effective_search_options`와 canonical hash를 만든다. Spring은 이 값을 그대로 저장하고 반환한다. `/results`는 후보 실행 전에 옵션 hash, feature 버전과 context 버전을 검증한다. 통합 응답은 기존 hash 미결합 컨텍스트를 유지한다.

DB 원본 쿼리의 소스 캔들은 후보 조회가 성공하고 후보가 있을 때 읽는다. `/results`는 최신 시장 데이터를 읽을 수 있어 완료 응답 저장 전의 비캐시 재시도는 결과가 달라질 수 있다. 이동 가능한 계산 컨텍스트와 Redis 실행·등급 조율은 별도 책임이다.

## 재시도 실행권

단계별 검색은 단계별 멱등 키를 요구한다. 제공자 호출과 주요 검색 전에 실행권을 확보하고 완료 결과는 재사용하며 변경된 payload는 거절한다. Redis 오류 시 실행을 차단한다. 일치하는 실행 토큰만 완료·해제가 가능하다. 기술적 재시도와 새 논리 요청은 구분한다. 이미지 교체, 프롬프트·등급 변경에는 새 요청 ID가 필요하다.

### Progressive 등급 고정

각 progressive 단계의 실행이나 캐시 응답 재사용 전에 검색 전용 Redis에서 `request_id`와 접수 등급을 원자적으로 고정·검사한다. 초기 기록은 `/input-pattern`만 만들 수 있다. 프로세스와 단계 사이에서 공유하며 prompt나 옵션 변경으로 승급할 수 없다. 요청 payload hash는 정규화된 최상위 등급을 포함하므로 누락과 명시적 FREE는 동일하다.

등급 불일치는 공급자 호출·검색·캐시 재사용 전에 HTTP 409 `ACCOUNT_TIER_MISMATCH`를 반환한다. `/results`에서 기록이 없거나 만료되면 HTTP 409 `ACCOUNT_TIER_CONTEXT_MISSING`, 기록 손상이나 Redis 장애는 HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`을 반환한다. 결과 요청의 값으로 누락된 기록을 다시 만들지 않는다. 기록이 없으면 새 논리 요청으로 입력 단계를 다시 시작한다. prompt 수정이나 접수 등급 변경도 새 요청 ID를 사용한다.

기록 TTL은 완료 응답 TTL과 진행 중 TTL의 합이며 동일 등급 검사 시 갱신한다. 사용자·계정·결제 상태는 저장하지 않는다. 계산용 checkpoint는 자체 완결성을 유지하고, 권한 일관성 확인에는 이 Redis 기록이 추가로 필요하다. 실행 버전 `account-policy-v1`로 이전 응답 캐시를 격리한다. Spring이 필드를 보내기 전에 검색서버의 수신 지원을 배포한다. 전환 시 진행 중 검색을 마치고, 등급 기록이 없는 이전 checkpoint는 새 입력 단계 요청으로 다시 만든다.


[Redis 구현과 장애 시 보장 범위](code/IDEMPOTENCY_ko.md)

[영문 문서](../../../eng/search-engine/application/POLICY.md)
