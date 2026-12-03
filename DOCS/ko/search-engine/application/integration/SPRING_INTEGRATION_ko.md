# 백엔드 연동 계약

이 문서는 Spring과 FastAPI 검색 엔진 서버 사이의 프로젝트 간 계약만 다룬다. 검색 서버 내부 구현은 [PIPELINE_ko.md](../../PIPELINE_ko.md)에 기록하며, 이 계약에 영향을 주지 않는 Spring 내부 구현 선택은 Spring이 결정한다.

## 1. 서비스 경계

Spring은 인증, 권한, 사용자 대상 영속화, 결제 또는 크레딧 변경, 채팅 상태, 첨부 권한, 내구성 있는 검색 orchestration, 최종 결과 저장을 소유한다.

검색 엔진 서버는 차트 메타데이터와 형상 추출, 검색 의도 해석, 원본 OHLCV 조회, fixed-window feature 생성, 과거 후보 검색, 재랭킹, 구조화된 검색 응답을 소유한다. 쓰기는 분석 소유 cache, read model, feature index, 멱등성 상태로 제한한다.

## 2. Endpoint

| Endpoint | 입력 | 목적 |
| --- | --- | --- |
| `POST /api/v1/searches/input-pattern` | multipart `request` JSON과 선택 `image` | 원본 차트를 분석하고 이식 가능한 검색 checkpoint 반환 |
| `POST /api/v1/searches/results` | JSON | 저장된 checkpoint로 후보 검색과 재랭킹 수행 |
| `POST /api/v1/searches` | multipart `request` JSON과 선택 `image` | 하위 호환 integrated 분석·검색 |
| `POST /api/v1/analysis/search` | JSON | 내부 image-free integrated 검색 |

multipart part 이름은 정확히 `request`, `image`다. 이미지는 선택이지만 전달하면 JPEG 또는 PNG여야 하며 설정된 byte, pixel, dimension 제한을 지켜야 한다. 전체 payload와 오류 schema는 [API_CONTRACT_ko.md](API_CONTRACT_ko.md)를 따른다.

## 3. Progressive Checkpoint 계약

`/input-pattern`의 성공 응답은 다음 progressive V2 checkpoint 필드를 반환한다.

```text
input_pattern
search_context
effective_search_options
effective_search_options_hash
```

Spring은 이 값을 응답 그대로 저장하고 다시 전달한다. feature vector를 재구성하거나 effective option 또는 canonical option hash를 다시 계산하지 않는다. `search_context`는 Python process나 임시 파일에 의존하지 않는 self-contained JSON이다.

`/results`는 후보 검색 전에 effective option hash, `featureVersion`, `contextSchemaVersion`을 검증한다. HTTP `409` version/hash mismatch는 데이터를 수정해 재시도하지 않고 검색 계약 실패로 처리해야 한다.

## 4. 멱등성 계약

Progressive 기술 재시도는 stage별 header를 사용한다.

```text
Idempotency-Key: chart-search:{requestId}:input-pattern
Idempotency-Key: chart-search:{requestId}:results
```

유효한 stage별 header는 필수다. OpenAI 호출이나 주요 검색 작업 전에 Redis 실행 소유권을 획득한다. 동시 중복은 `REQUEST_IN_PROGRESS`, 다른 payload로 key를 재사용하면 `IDEMPOTENCY_KEY_REUSED`, 멱등성 저장소를 사용할 수 없으면 `IDEMPOTENCY_STORE_UNAVAILABLE`을 반환한다. 완료 응답은 stage를 다시 실행하지 않고 재사용한다.

검색 전용 멱등성 Redis는 Spring Session 또는 SSE Redis와 공유하지 않는다.

## 5. 결과 계약

정상 검색 결과는 HTTP 200 domain 응답이며 다음 상태 중 하나를 사용한다.

```text
ok
needs_clarification
invalid_request
not_found
failed
```

Progressive infrastructure·contract 실패는 machine-readable code와 함께 HTTP `400`, `409`, `503`을 사용한다. Spring은 오류 code를 보존하고 가능한 `request_id`, `thread_id`, `user_message_id`를 trace key로 사용한다.

Progressive 검색이 정상 처리돼도 `result_set.status=not_found`일 수 있다. 예상 가능한 market data, candidate repository, ranking data 실패는 `market_data_lookup_failed`, `candidate_search_failed`, `ranking_failed` 같은 구조화 warning으로 반환하며 raw provider·database 예외는 계약에 포함하지 않는다.

## 6. 프로젝트 간 연동 완료 조건

다음을 만족하면 연동이 완료된 것으로 본다.

- Spring이 문서화된 multipart 또는 JSON 형태와 안정적인 `request_id`를 전송한다.
- Progressive 재시도에 정확한 stage별 idempotency key를 사용한다.
- Spring이 V2 checkpoint와 effective option을 변경 없이 저장하고 반환한다.
- Spring이 HTTP contract/infrastructure 오류와 HTTP 200 domain 결과를 구분한다.
- 사용자 대상 영속화와 상태 변경은 계속 Spring이 소유한다.

세부 계약:

- [API_CONTRACT_ko.md](API_CONTRACT_ko.md)
- [PROGRESSIVE_ENDPOINTS_FOR_SPRING_ko.md](PROGRESSIVE_ENDPOINTS_ko.md)
- [검색서버 설정](../../operations/CONFIGURATION_ko.md)
- [모니터링 메인서버 연동](../../monitoring/integration/MAIN_SERVER_INTEGRATION_ko.md)


## 이미지 재첨부 결과

`needs_clarification`, `image_replacement_required`, `missing_fields=["image"]`는 이미지 인식 실패에 따른 재첨부 요청이다. 이 code 조합으로 재첨부 안내를 현지화하며 `warnings[].message`를 필수 사용자 문구로 파싱하거나 전달하지 않는다. 성공 checkpoint 저장이나 `/results` 호출을 진행하지 않는다. 요청·메시지 상태 저장은 Spring이 소유한다. 검색 서버는 이 거절 응답을 성공 검색 결과가 아닌 전용 멱등성 Redis의 완료 응답으로 저장한다.

동일한 기술 재시도는 저장된 응답을 재사용한다. 다른 이미지 첨부는 새 논리 요청이므로 새 `request_id`와 그에 대응하는 stage key를 사용한다. 이미지 바이트를 바꾸면서 기존 key를 재사용하면 `IDEMPOTENCY_KEY_REUSED`를 반환한다. Redis 실행 버전 `image-metadata-v1`는 현재 이미지 검증 및 로컬 자연어 경고 정책 이전 응답을 격리하며 기존 key는 정상 TTL로 만료된다. 서로 다른 실행 버전은 소유권을 공유하지 않으므로 버전 전환 배포에서는 진행 중인 요청을 마친 뒤 전환한다.

## 계정 등급과 조건 미반영 안내

두 progressive 단계와 통합 요청의 최상위에 `account_tier: "FREE" | "PAID"`를 전달한다. 누락은 FREE이며 명시적 null이나 다른 값은 거절한다. 이용 권한 판단은 Spring이 담당하고 접수 당시 등급을 저장해 모든 단계·재시도에 동일하게 전달한다.

FREE는 외부 AI를 호출하지 않는다. 복잡한 문구에는 `account_tier_restricted`를 반환하면서 일반 차트 모양 검색을 계속하며, 해당 조건은 반영하지 않는다. PAID는 설정된 고급 처리를 허용하되 외부 호출을 강제하지 않는다. 입력 경고는 최종 결과와 재조회까지 보존한다. `/results`는 입력 경고를 재생성하지 않는다.

결과 DTO, `search_context`, effective options hash는 유지한다. 검색 Redis가 접수 등급을 보관한다. 변경된 등급은 HTTP 409 `ACCOUNT_TIER_MISMATCH`로 거절하고, `ACCOUNT_TIER_CONTEXT_MISSING`은 등급 기록 만료·누락이므로 새 논리 요청으로 입력 단계를 다시 시작한다. Redis 장애는 HTTP 503으로 중단한다. 검색서버 수신 지원을 먼저 배포하고 전환 시 진행 중 요청을 마친다. 이전 checkpoint는 입력 단계부터 다시 생성한다.

[영문 문서](../../../../eng/search-engine/application/integration/SPRING_INTEGRATION.md)

## 후보 오류 계약 전달사항

현재 검색서버는 `candidate_search_failed`와 기존 warning 형태를 유지한다. 후속 계약안은 선택적 `warnings[].reason`이며 이번 구현은 이를 응답하지 않는다(API 계약 참고). Spring warning DTO는 code/message만 선언하고 알 수 없는 필드를 엄격하게 처리하므로 새 필드를 보내기 전에 DTO 수용을 먼저 반영해야 한다. 현재 Spring의 `SearchEngineFailureCodeMapper.fromResponse`는 warning code만 받아 이 실패를 `SEARCH_ENGINE_UNAVAILABLE`로 바꾸므로 timeout 구분이 사라진다. Spring은 응답 DTO와 결과·체크포인트·오류 저장 및 재조회에서 reason을 보존하고 `repository_timeout`은 timeout 안내(기존 `SEARCH_ENGINE_TIMEOUT` 활용 가능), 실제 repository 접근 불가는 연결 불가 안내로 구분해야 한다. 기존 캐시 응답 등 reason이 없으면 일반 오류 fallback을 유지한다. `repository_invalid_response`는 데이터·인덱스 실패이며 연결 단절의 증거로 쓰지 않는다. 진단 message를 파싱하지 않는다. Spring·프론트 변경은 별도 연동 작업이며 검색서버만 배포해도 현재 공개 오류 코드나 화면 문구가 바뀌지는 않는다. 해당 프로젝트에서 통합·단계별 실패, 저장·재조회, reason 없는 응답을 검증해야 한다.
