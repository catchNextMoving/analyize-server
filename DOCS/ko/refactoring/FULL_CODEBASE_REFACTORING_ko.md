# 전체 코드베이스 리팩터링 검수 및 진행 기록

영문 문서: [Full Codebase Refactoring Audit and Progress Record](../../eng/refactoring/FULL_CODEBASE_REFACTORING.md)

## 1. 문서 목적과 현재 상태

이 문서는 Search Engine Server 전 범위의 유지보수성 및 코드 품질 검수 기록이다. 최초 검수 계획, 단계별 발견 문제, 정책 결정, 실제 구현, 검증 결과와 남은 작업을 한곳에서 추적한다. 일반 기능 문서는 현재 동작과 계약을 설명하고, 이 문서는 그 동작에 도달한 리팩터링 판단과 진행 상태를 설명한다.

| 항목 | 현재 값 |
| --- | --- |
| 프로젝트 | `catchnexttrading` / `analyze` |
| 서비스 | Search Engine Server |
| 작업 브랜치 | `refactor/cohesive-subpackages` |
| 진행 상태 | 1~6단계 주요 구현, 후속 보완, 기능 중심 모듈 재구성과 혼합 책임 클래스 분리를 로컬에서 완료 |
| 완료 단계 | 계약·도메인 강화, provider·timeout 경계, 후보/랭킹 정확성, 이미지/OCR 실패 경계, 서비스 계층 재구성, API·앱 조립 강화, 기능별 모델·조회 계약·어댑터 분리, 계산·매핑·체크포인트·조립 책임 분리 |
| 다음 단계 | 이번 책임 분리 범위에 남은 지적 없음; 대표 운영 데이터 측정과 비활성 OpenAI 경로는 별도 정책 시 진행 |
| 최근 검증 | 회귀: `567 passed, 5 skipped`; 격리 PostgreSQL·Redis 연동: `5 passed`; 각 실행에서 기존 캐시 경고 1개 |
| 최종 수정일 | 2026-09-11 |

현재 패키지 경계, 모델 소유권, 입출력과 의존 규칙은 [코드 구조 안내](../search-engine/code/CODE_STRUCTURE_ko.md)에 정의한다. 기능 중심 재구성과 책임 분리는 로컬 검증을 마쳤다. 이 로컬 결과만으로 배포 준비나 프론트·Spring·검색서버 전체 흐름이 검증된 것은 아니다.

기본 전체 테스트는 567개 통과이며 격리 서비스 환경 변수가 없는 연동 테스트 5개를 건너뛰었다. 이어서 `scripts/run_integration_tests.py`로 PostgreSQL 18과 Redis 8.2 임시 컨테이너를 생성해 연동 테스트 5개를 모두 통과했고, 컨테이너도 정리했다. 각 실행에서 기존 pytest 캐시 디렉터리 경고 1개가 발생했다. Ruff 정적·서식 검사가 통과했다. 전체 OpenAPI 정의와 통합·입력·결과 응답 11개 스냅샷이 클래스 분리 전과 동일하다. 계산식, 식별자·옵션 정책과 SQL 본문은 유지한다. 패키지 경계 테스트 5개는 어댑터 의존 방향, 공통 값 독립성, 순환 import 부재, 랭킹의 교환 계약 독립성과 흐름 조정의 구체 어댑터 독립성을 검사한다. 추가한 테스트 사례 19개는 새 경계, 응답 매핑, 가중치 검증, 체크포인트 결합·복원, 조기 실패와 응답 간 독립성을 다룬다.

이번 책임 분리에서는 `RankingService`의 외부 결과 생성을 application 매핑으로 옮기고, 요청 해석은 내부 실패 결과를 반환하도록 변경했다. `SearchCheckpointBuilder`가 컨텍스트·입력 패턴 생성과 V2 옵션 결합을, `QueryCandleLoader`가 지연 DB 캔들 복원을 맡는다. `AnalysisService`와 `QueryPreparationService`는 협력 객체를 명시적으로 주입받으며 기본 객체 생성과 어댑터 선택은 `bootstrap.py`에 둔다. 쿼리 소스 선택, feature 조립과 후보 실행은 현재 응집된 책임을 유지하며 추가 래퍼를 만들지 않는다.

이전 단계 기록(2026-08-24): 4-A, 4-B와 5단계 첫 lifecycle 묶음은 커밋 `7165cc8`, `e9fd1ff`, `79fa2d7`에 기록했다. 5단계 나머지 서비스 분리와 6단계 앱 조립은 `811e715`, `85952d5`에 기록했다. 최종 후보 보충, 잘못된 candle 실패 변환, 호환 delegation 제거는 `33bfab8`에 기록했다. 해당 과거 브랜치는 push됐고 `develop` 대상 pull request #8에서 추적했다.

## 2. 검수 목표와 원칙

이번 검수의 목표는 단순한 스타일 정리가 아니다. 외부 계약 불일치, 잘못된 입력이 내부 계산까지 침투하는 문제, 무제한 외부 I/O, 실패 원인이 사라지는 예외 처리, 요청 간 공유 자원 낭비, 비대 모듈과 중복 정책처럼 운영 장애나 검색 품질 저하로 이어질 수 있는 구조를 우선 제거한다.

- Spring이 소유하는 인증, 결제, 영속 검색 상태와 사용자 데이터의 책임은 변경하지 않는다.
- 외부 JSON 계약은 Pydantic 경계에서 검증하고 내부 계산 객체와 분리한다.
- 합의된 정책값은 코드 한곳에 정의하고 스키마, 서비스, 프롬프트와 문서에서 동일하게 사용한다.
- 검색 품질에 영향을 주는 입력을 조용히 추측하지 않는다. 사용할 수 없으면 `needs_clarification` 또는 구조화된 오류로 중단한다.
- 예상 가능한 외부 실패는 타입이 있는 내부 오류로 변환하고 프로그래밍 오류까지 포괄적으로 삼키지 않는다.
- 긴 작업은 ASGI 이벤트 루프를 막지 않으며 동시성과 시간 예산을 제한한다.
- 동작 변경에는 회귀 테스트를 함께 추가하고 영문·한글 계약 문서를 동기화한다.

위험도는 다음 기준으로 분류한다.

| 위험도 | 판단 기준 |
| --- | --- |
| 높음 | 외부 계약 파손, 잘못된 검색 결과, 무제한 자원 사용, 요청 중복 실행 또는 장애 은폐 가능성 |
| 중간 | 데이터 불변식 훼손, 환경별 동작 불일치, 유지보수 중 회귀 가능성, 불필요한 비용·지연 |
| 낮음 | 중복 코드, 이름 충돌, 불명확한 책임, 테스트와 디버깅 난이도 증가 |

## 3. 최초 6단계 검수 계획

이전 계획의 디렉터리 이름은 당시 구조를 나타낸다. 현재 위치는 코드 구조 안내를 따른다.

검수 순서는 외부 입력에서 내부 기반 계층과 실행 흐름을 거쳐 검색 알고리즘으로 들어가도록 정했다. 앞 단계의 계약과 불변식이 안정돼야 뒤 단계의 품질 판단을 신뢰할 수 있기 때문이다.

| 단계 | 검수 범위 | 순서 선정 이유 | 상태 |
| --- | --- | --- | --- |
| 1 | `app/api`, `app/schemas`, 외부 계약과 도메인 입력 불변식 | 잘못된 입력과 계약 불일치를 먼저 차단해 내부 전제를 안정화 | 빈 `request_id` 후속을 포함해 완료 |
| 2 | `app/core`, `app/clients`, `app/repositories`, 설정과 외부 I/O | 모든 서비스가 의존하는 timeout, 오류 경계, 연결 정책 정비 | `APP_ENV`, market identity, repository 계약과 PostgreSQL pool 후속까지 완료 |
| 3 | 저장소, 동시성, PostgreSQL/Redis 경계와 idempotency | 분석 판단 전에 영속성과 실행 소유권을 안정화 | 완료 |
| 4-A | 일반 feature, 후보 조회, 유사도와 reranking | 데이터 무결성, 점수 정확성, 결정적 순서 검증 | 수치 helper 의미 대조와 선택적 중앙화까지 완료 |
| 4-B | 이미지 입력, OCR, 차트 영역과 캔들 형상 추출 | 품질 gate와 유지보수 가능한 전처리 경계 확립 | 전처리 측정·공유와 public test seam 후속까지 완료 |
| 5 | 서비스 계층: symbol resolution, progressive 실행, `AnalysisService` | 오케스트레이션 중복과 불일치한 실패 처리 제거 | 완료 |
| 6 | API·앱 조립, lifecycle, readiness, CORS와 최종 통합 | 서비스 리팩터링 후 HTTP·배포 경계 검증 | 완료 |

## 4. 검수 중 확정한 정책 결정

| 결정 | 확정 내용 |
| --- | --- |
| `top_k` 의미 | 사용자에게 최종 반환하는 결과 수 |
| 허용 결과 수 | `10`, `20`, `30`만 허용 |
| 내부 후보 수 | `top_k * 10`; 각각 `100`, `200`, `300` |
| 알 수 없는 필드 | 외부 요청과 응답 모델에서 거절 |
| JSON 필드 이름 | 기존 Spring-progressive alias 유지, Python 내부 snake_case 사용 |
| 검색 작업 시간 | 전체 검색 작업의 I/O 시간 예산 최대 60초 |
| 이미지 원본 크기 | 최대 8 MiB; 검색 서버 경계에서도 방어 검증 |
| 이미지 decode 크기 | 최대 12,000,000 pixel, 한 변 최대 4096px |
| 형상 품질 | `quality_score < 0.35`는 검색에 사용하지 않음; 정확히 `0.35`는 허용 |
| 저품질 전체 이미지 | `needs_clarification`, `missing_fields=["image"]`, `low_image_quality` 반환 |
| 사용자 안내 | `이미지 품질이 저조합니다. 다른 이미지를 선택해 주세요.` |
| 이미지 캔들 수 미확정 | 명시 window와 신뢰할 수 있는 추정값이 모두 없으면 추출 중단; 48개 probe/default 금지 |
| 이미지 특징 추출 실패 | `needs_clarification`, `missing_fields=["image"]`, `image_candle_extraction_failed` 반환 |
| 추출 실패 사용자 안내 | `이미지로부터 차트 특징을 추출하지 못했습니다. 이미지를 다시 첨부해 주세요.` |
| 현재 provider 경로 | 현재 설정은 metadata `local_ocr`, intent heuristic이며 비활성 OpenAI 구현은 명시적으로 보류 |
| 애플리케이션 환경 | `local`, `test`, `development`, `staging`, `production`; `dev`, `stage`, `prod`는 각각 정식 이름으로 정규화하고 그 외 값은 시작 시 거절 |
| PostgreSQL pool | 프로세스당 최소 1, 최대 `SEARCH_MAX_CONCURRENCY` 기본값, 획득 timeout 5초; FastAPI lifespan에서 열고 닫으며 readiness도 같은 pool의 실제 연결을 사용 |

## 5. 1단계: 외부 API 계약과 스키마

### 발견 문제

| 위험도 | 문제 | 영향 |
| --- | --- | --- |
| 높음 | `top_k`가 `1..3000`으로 선언돼 최종 결과 수 정책과 달랐음 | 과도한 후보·응답 및 Spring 계약 불일치 |
| 높음 | 내부 후보 배수가 5로 하드코딩되어 확정 정책인 10배와 달랐음 | recall과 자원 정책이 호출 경로별로 달라질 가능성 |
| 높음 | 일부 외부 모델만 `extra="forbid"`를 사용했음 | 오탈자·폐기 필드가 조용히 무시될 수 있음 |
| 높음 | `model_copy(update=...)`가 Pydantic validator를 우회했음 | OpenAI/heuristic 변경값이 검증 없이 내부로 침투 |
| 중간 | timezone 없는 datetime, 역전된 기간, NaN/Infinity 허용 여지 | 검색 범위, canonical hash와 DB 비교 오류 |
| 중간 | `window_size`와 feature vector 길이 관계 미검증 | 잘못된 progressive context 재사용 가능성 |
| 중간 | rerank weight가 전부 0이어도 유효했음 | 의미 없는 점수 구성 허용 |
| 중간 | 필수 `request_id`가 빈 문자열을 허용 | 추적 및 논리 요청 식별자가 사라지거나 모호해질 수 있음 |
| 중간 | domain candle/window/candidate 생성 불변식 부족 | 오류가 검색 후반까지 지연 |
| 낮음 | 외부 schema와 내부 dataclass가 모두 `CandidateListing` | 객체 경계와 import가 불명확 |

### 구현한 개선

- 모든 외부 모델의 기반인 `ContractModel`에 `extra="forbid"`, `allow_inf_nan=False`를 적용했다.
- `top_k`를 `10/20/30`으로 제한하고 기본값 20을 유지했다.
- integrated와 progressive 요청·응답 모델 전체에 공통 trim·non-empty `RequestId` 계약을 적용했다.
- 후보 수는 항상 `top_k * 10`이며 다른 `candidate_pool_size`는 domain 생성 단계에서 실패한다.
- OpenAI prompt와 JSON schema도 동일한 결과 수 정책으로 맞췄다.
- 기존 Spring progressive payload의 camelCase alias와 `by_alias=True` 직렬화를 유지했다.
- datetime은 timezone offset을 요구하고 UTC로 정규화하며 기간 순서를 검증한다.
- 지원 window size와 `featureVector == window_size * 4`를 검증한다.
- rerank weight 중 하나 이상은 양수여야 하며 모든 수치가 유한해야 한다.
- `Candle`, `WindowFeature`, `CandidateSegment`에 OHLC, 시간, 차원과 수치 불변식을 추가했다.
- 내부 listing은 `CandidateListingRecord`로 이름을 바꾸고 mutable sequence를 tuple로 정규화했다.
- canonical JSON에 `allow_nan=False`를 적용했다.
- 내부 모델 갱신은 dump → update → `model_validate`를 거치는 `_validated_update`로 통일했다.

현재 처리 상태: 빈 `request_id` 후속 계약을 포함해 1단계 발견 사항을 모두 해결했다. integrated와 progressive 계약 전체에서 request identifier를 trim하고 빈 값을 거절한다.

주요 코드: [analysis.py](../../../app/contracts/search.py), [시장 모델](../../../app/market_data/models.py), [패턴 모델](../../../app/candle_features/models.py), [검색 모델](../../../app/similarity_search/models.py), [canonical.py](../../../app/core/canonical.py), [search_intent.py](../../../app/search_intent/resolution.py)

검증: 알 수 없는 필드, 허용되지 않은 결과 수, timezone·기간, NaN/Infinity, feature 차원, domain 불변식과 내부 update 재검증을 추가했다.

관련 테스트: [test_contract_validation.py](../../../tests/test_contract_validation.py), [test_canonical.py](../../../tests/test_canonical.py), [test_search_intent.py](../../../tests/test_search_intent.py), [test_candidates.py](../../../tests/test_candidates.py)

## 6. 2단계: core, client, repository 기반 계층

### 발견 문제

| 위험도 | 문제 | 영향 |
| --- | --- | --- |
| 높음 | PostgreSQL statement timeout과 전체 요청 잔여 시간 연동 부재 | 느린 query가 worker를 장시간 점유 |
| 높음 | 원본 candle 조회 상한 부재 | 대량 row와 메모리 사용 가능성 |
| 높음 | OpenAI client를 extractor/request별로 생성 | connection pool 재사용 실패와 연결 비용 증가 |
| 높음 | provider/repository 실패와 일반 예외가 혼재 | 장애와 코드 버그 구분 실패 및 원인 은폐 |
| 높음 | 원본 candle 조회가 symbol만 사용하고 확정된 exchange·market type을 무시 | 사용자 source chart와 다른 시장의 query feature를 만들 수 있음 |
| 중간 | backend, timeout 관계, timezone 등 설정 검증 부족 | 잘못된 배포 설정을 첫 요청까지 발견하지 못함 |
| 중간 | `APP_ENV`가 비어 있지 않은 임의 문자열을 허용 | production 오탈자가 local 환경 우선순위를 선택하고 production 전용 시작 검증을 우회할 수 있음 |
| 중간 | 설정 repr에 API key와 DB/Redis password 노출 가능 | 로그·디버깅 중 비밀정보 유출 가능성 |
| 중간 | production/local DB 변수 fallback 경계 불명확 | 환경 간 데이터 소스 혼선 |
| 중간 | Redis/PostgreSQL이 전체 검색 잔여 예산을 알지 못함 | 상위 요청 이후에도 I/O 지속 가능성 |
| 중간 | PostgreSQL repository 작업마다 물리 연결을 새로 열고 닫음 | 동시 검색에서 연결 수립 비용과 DB 부하가 반복됨 |
| 낮음 | interval duration mapping 중복 | 새 interval 변경 시 경로 불일치 |
| 낮음 | repository 기반 클래스가 `NotImplementedError`를 사용하고 PostgreSQL symbol query 직접 테스트가 부족 | 구현 계약 불일치를 runtime에야 발견하고 중요한 SQL identity 동작을 회귀 테스트로 막지 못함 |

### 구현한 개선

- `Settings.__post_init__`에서 backend, prefix, timezone, timeout, ratio, TTL과 자원 한도를 검증한다.
- OpenAI timeout은 60초 전체 예산보다 작게, idempotency in-progress TTL은 최소 60초로 제한했다.
- 비밀 설정을 `repr=False`로 만들고 빈 문자열과 local/production DB 변수 우선순위를 정규화했다.
- [external_io.py](../../../app/shared/external_io.py)에 provider/repository timeout, unavailable, invalid response, result-limit 오류 계층을 만들었다.
- 앱 전체에서 재사용하는 [OpenAIClient](../../../app/adapters/openai_client.py)를 만들고 lifespan에서 열고 닫는다.
- OpenAI empty text, invalid JSON, non-object payload를 `ProviderInvalidResponse`로 변환한다.
- PostgreSQL은 read-only로 연결하고 connect/query timeout을 전체 잔여 예산에 맞춘다.
- DB driver 오류는 `RepositoryTimeout` 또는 `RepositoryUnavailable`로 변환한다.
- 원본 candle query에 `DATABASE_MAX_SOURCE_CANDLES + 1` limit을 적용하고 기본 3000개 초과를 명시적으로 실패시킨다.
- Redis command 전에 잔여 예산을 확인하고 idempotency 장애를 구조화 로그로 기록한다.
- 시간봉 길이 계산을 [intervals.py](../../../app/market_data/intervals.py)로 통합했다.
- integrated와 progressive 원본 candle 조회가 catalog에서 확정한 symbol, exchange와 market type을 요구하게 했고 PostgreSQL의 symbol-only market 우선순위를 제거했다.
- 남은 `NotImplementedError` repository 기반을 구조적 `Protocol` 계약으로 교체하고 PostgreSQL market-symbol SQL·row 및 source-market identity 직접 테스트를 추가했다.
- `APP_ENV`를 확정된 값과 alias로만 허용하고 `staging`/`production`은 production DB 우선순위 및 auto backend의 DB URL 필수 검증을 적용했다.
- 프로세스마다 하나의 PostgreSQL connection pool을 구성해 세 repository와 readiness가 공유한다. 기본 최소/최대 크기는 `1`/`SEARCH_MAX_CONCURRENCY`, 기본 획득 timeout은 5초이며 모두 환경변수로 조정할 수 있다.
- pool은 FastAPI lifespan에서 열고 닫고, 연결 획득 timeout도 요청 잔여 시간과 설정값 중 작은 값을 사용하며 timeout을 `RepositoryTimeout`으로 변환한다.

현재 처리 상태: timeout, 비밀값 은폐, canonical JSON, provider 재사용, 오류 경계, 원본 candle의 정확한 market identity, 구조적 repository 계약, `APP_ENV` 검증과 PostgreSQL pool까지 모두 해결했다. PostgreSQL·Redis runtime readiness도 실제 공유 연결을 확인한다. 비활성 OpenAI adapter에는 잘못된 timezone 방어 fallback이 남아 있지만 활성 application 구성은 adapter 생성 전에 잘못된 timezone을 거절하므로 해당 비활성 경로 변경은 보류한다.

주요 코드: [config.py](../../../app/core/config.py), [openai_client.py](../../../app/adapters/openai_client.py), [postgres.py](../../../app/adapters/postgres.py), [redis.py](../../../app/adapters/redis.py), [시장 조회 계약](../../../app/market_data/ports.py), [PostgreSQL 캔들 어댑터](../../../app/market_data/adapters/postgres_candles.py)

검증: 설정 경계·비밀 repr, OpenAI client 재사용과 오류 변환, PostgreSQL timeout/read-only/close, row 상한, Redis fail-closed 회귀 테스트를 추가했다.

관련 테스트: [test_config.py](../../../tests/test_config.py), [test_openai_client.py](../../../tests/test_openai_client.py), [test_openai_metadata.py](../../../tests/test_openai_metadata.py), [test_postgres.py](../../../tests/test_postgres.py), [test_redis.py](../../../tests/test_redis.py), [test_progressive_idempotency.py](../../../tests/test_progressive_idempotency.py)

## 7. 3단계: 서비스 오케스트레이션과 동시성

### 발견 문제

| 위험도 | 문제 | 영향 |
| --- | --- | --- |
| 높음 | 전체 검색을 관통하는 60초 예산 부재 | queue, OCR, DB, provider 합산 시간이 정책 초과 가능 |
| 높음 | blocking 검색 thread와 하위 I/O가 deadline 미공유 | thread와 외부 호출이 독립적으로 길어질 수 있음 |
| 높음 | 서비스의 광범위한 `Exception` catch | 프로그래밍 오류가 `failed` 또는 빈 결과로 은폐 |
| 중간 | OpenAI client 수명과 FastAPI app 수명 분리 | endpoint별 연결 정책 불일치 |
| 중간 | 요청 ID가 thread와 하위 로그까지 전파되지 않음 | 단계별 지연·실패 상관분석 곤란 |
| 중간 | 내부 Pydantic 갱신이 validator 우회 | 서비스 중간 계약 불변식 훼손 |

### 구현한 개선

- [deadline.py](../../../app/core/deadline.py)에 monotonic clock 기반 60초 검색 deadline과 request ID context를 추가했다.
- `SearchTaskRunner`는 bounded thread 실행 전에 context를 설정하며 limiter 대기도 전체 예산에 포함한다.
- OpenAI, PostgreSQL, Redis와 OCR은 자체 최대 timeout과 전체 잔여 예산 중 작은 값을 사용한다.
- blocking 검색은 `anyio.to_thread.run_sync`와 `CapacityLimiter`로 실행해 event loop를 막지 않고 동시 실행 수를 제한한다.
- FastAPI lifespan이 공유 OpenAI/Redis client의 open/close를 담당한다.
- integrated, input-pattern, results endpoint는 같은 app-scoped client와 runner를 사용한다.
- 서비스는 예상 가능한 `RepositoryError`만 변환하고 나머지 코드 오류는 숨기지 않는다.
- provider/repository 로그에 `request_id`, `failure_stage`, `error_type`, `elapsed_ms`를 추가한다.
- idempotency canonical payload에서 비표준 JSON을 거절하고 Redis 소유권 실패는 fail-closed를 유지한다.

주요 코드: [concurrency.py](../../../app/core/concurrency.py), [deadline.py](../../../app/core/deadline.py), [main.py](../../../app/main.py), [analysis.py](../../../app/api/analysis.py), [analysis_service.py](../../../app/application/analysis_service.py)

검증: deadline 생성·해제, 잔여 시간, concurrency limit, context 전파, 하위 I/O budget, repository 예상 오류와 코드 오류의 구분, progressive idempotency 회귀를 확인했다.

3단계 누적 전체 테스트: `228 passed, 1 skipped`

## 8. 4단계: 이미지 입력, OCR, 형상 추출과 모듈 분리

### 발견 문제

| 위험도 | 문제 | 영향 |
| --- | --- | --- |
| 높음 | 검색 서버 자체 image byte/decode 제한 부재 | 상위 제한 우회·오설정 시 메모리와 CPU 과다 사용 |
| 높음 | 보간으로 point가 채워지면 품질 0.35 미만도 검색 가능 | 직접 검출 근거가 부족한 검색 결과 생성 |
| 높음 | 저품질 tail patch가 DB 원본을 덮을 가능성 | 정상 DB feature를 불확실한 이미지로 악화 |
| 높음 | OCR 전체 confidence가 낮아도 OCR-only metadata 사용 가능 | 잘못 읽은 종목·시간봉·기간으로 검색 |
| 중간 | RapidOCR 모델 반복 생성과 동시 inference 정책 부재 | 초기화 비용과 native runtime 경합 |
| 중간 | OCR raw 예외 메시지가 warning에 섞임 | 내부 환경 노출과 장애 분류 실패 |
| 중간 | OCR debug crop 파일명 고정 | 동시 요청 결과 덮어쓰기 |
| 중간 | colored/monochrome/fallback 가격 정규화 불일치 | 동일 형상이 경로별로 다른 feature 생성 |
| 낮음 | `chart_shape.py` 약 1715줄에 다수 책임 집중 | 변경 영향이 넓고 단위 검증이 어려움 |

### 구현한 개선

#### 이미지 제한

- Starlette 표준 parser에 multipart 입력을 stream으로 전달하고, `Content-Length`가 없는 요청도 실제 body 상한을 독립적으로 강제한다.
- image part 최대 8 MiB, multipart overhead 1 MiB를 적용하고 upload part를 제한된 chunk 단위로 읽는다.
- JPEG/PNG signature만 허용하며 명시된 MIME이 실제 format과 다르면 거절한다.
- PNG/JPEG header에서 decode 전 크기를 읽고 12,000,000 pixel 또는 한 변 4096px 초과를 차단한다.
- 크기 위반은 `413`과 `MULTIPART_BODY_TOO_LARGE`, `IMAGE_TOO_LARGE`, `IMAGE_DIMENSIONS_TOO_LARGE` 중 해당 code를 반환한다.
- 프론트엔드와 Spring의 8MiB 정책을 신뢰하되 내부 경계의 방어 검증은 유지한다.

#### 저품질 이미지 중단

- 품질 정책을 [shape_quality.py](../../../app/chart_interpretation/shape/shape_quality.py)에 단일 정의했다.
- `quality_score < 0.35`이거나 실제 region detection과 명시적 layout fallback이 모두 없으면 `is_usable=False`다. fallback은 별도 표시하며 동일한 품질 임계값을 통과한 추출 근거가 있을 때만 사용할 수 있다.
- 전체 image fallback은 후보 검색을 하지 않고 `needs_clarification`, `missing_fields=["image"]`, `low_image_quality`와 `이미지 품질이 저조합니다. 다른 이미지를 선택해 주세요.`를 반환한다.
- tail patch가 저품질이면 patch만 건너뛰고 사용 가능한 DB source를 유지한다.

#### 캔들 수 미확정과 특징 추출 실패

- Spring이 명시한 `search_options.window_size`는 그대로 우선한다.
- 명시 window가 없으면 badge, 주기, 시간축 또는 pixel 기반의 신뢰할 수 있는 캔들 수 근거가 필요하며, 더는 48개 window를 임의 probe하지 않는다.
- 캔들 수를 끝내 확정하지 못하면 shape 전략과 후보 검색 전에 중단한다.
- 캔들 수 미확정 또는 기존 추출 경로의 최종 실패는 `needs_clarification`, `missing_fields=["image"]`, `image_candle_extraction_failed`, `이미지로부터 차트 특징을 추출하지 못했습니다. 이미지를 다시 첨부해 주세요.`를 반환한다.

#### OCR 신뢰도와 자원 수명

- local OCR confidence가 임계값 미만이면 OCR-only symbol, interval, date range, asset/instrument/product와 candle count를 확정하지 않는다.
- Spring이 명시한 구조화 metadata는 보존하며 hybrid backend에서는 OpenAI fallback이 실행될 수 있다.
- RapidOCR engine은 lazy singleton으로 재사용하고 초기화 lock과 inference lock을 분리했다.
- inference lock 대기는 전체 검색 잔여 예산으로 제한한다.
- dependency/실행 실패를 `OcrRuntimeError`로 변환하고 사용자 warning은 안전한 고정 문구만 사용한다.

#### Runtime 실패 경계와 region telemetry

- public local OCR 및 image shape extraction 경계는 inference 이후/OpenCV의 예상 밖 실패를 raw exception이나 분류되지 않은 HTTP 500으로 노출하지 않고 안전한 고정 warning으로 변환한다.
- 이 경계의 실패 로그에는 request ID, failure stage, exception type과 elapsed time만 남긴다.
- binned, colored, monochrome 및 normalization 전체 경로가 region method, confidence와 layout fallback 상태를 전달한다.
- `chart_region_detected`는 실제 grid/color region detector 성공만 뜻하고, `chart_region_fallback_used`가 layout fallback을 별도 기록한다. 품질이 충분한 fallback 근거는 탐지 telemetry를 왜곡하지 않으면서 계속 사용할 수 있다.
- debug crop은 요청별 `ocr-{uuid}` 디렉터리에 쓰고 파일 쓰기 성공 여부를 확인한다.

#### 책임 분리와 계산 일관성

1차 분리 후에도 약 1194줄과 여러 책임이 남아 있어 2026-08-24에 구조 보강을 수행했다. 명시적 runtime 경계를 추가한 현재 `chart_shape.py`는 약 1715줄에서 263줄의 공개 facade 및 orchestration 모듈로 축소됐다.

| 모듈 | 책임 | 규모 |
| --- | --- | --- |
| [chart_shape.py](../../../app/chart_interpretation/shape/chart_shape.py) | 안전한 runtime 경계, image decode, 전략 순서, window 선택, 품질 계산과 공개 API | 263줄 |
| [candle_detection.py](../../../app/chart_interpretation/image/candle_detection.py) | 공통 color detection 준비, mask 충분성, monochrome foreground | 약 109줄 |
| [image_candle_count.py](../../../app/chart_interpretation/image/image_candle_count.py) | colored·monochrome·x-profile·periodic candle 수와 visible x-range | 약 366줄 |
| [shape_sampling.py](../../../app/chart_interpretation/shape/shape_sampling.py) | binned sampling, point model, bucket·outlier·보간·정규화 | 약 582줄 |
| [shape_fallbacks.py](../../../app/chart_interpretation/shape/shape_fallbacks.py) | legacy colored 및 monochrome fallback 전략 | 약 345줄 |
| [candle_masks.py](../../../app/chart_interpretation/image/candle_masks.py) | 색상 후보, polarity, component·overlay 정리와 명시적 package API | 약 422줄 |
| [candle_count.py](../../../app/chart_interpretation/shape/candle_count.py) | pixel·badge·시간축 candle 수 evidence 병합 정책 | 약 101줄 |
| [shape_normalization.py](../../../app/chart_interpretation/shape/shape_normalization.py) | feature point 보간과 공통 image 가격 곡선 | 약 110줄 |
| [shape_quality.py](../../../app/chart_interpretation/shape/shape_quality.py) | 품질 임계값, region telemetry, 결과 사용 가능 여부와 안내문 | 42줄 |

- `chart_shape.py`의 mask private helper 20여 개 재노출을 제거하고 `candle_masks.py`에 작은 명시적 package API를 만들었다.
- OCR과 단위 테스트는 facade의 private 구현이 아니라 실제 소유 모듈을 직접 사용하도록 변경했다.
- shape point 보간도 feature point 보간과 같이 선형 이웃 순회로 바꿨다.
- 1404×648 합성 JPEG의 로컬 반복 측정에서 decode 평균은 약 1.77ms, chart-region 분석은 약 36.18ms로 region 계산이 약 20.4배 비쌌다. 이는 정책 SLA가 아니라 공유 경계 선택을 위한 상대 비용 측정이다.
- `ImageCandlePreprocessing`이 같은 decoded image의 48-window region과 trim 여부별 color detection을 lazy cache한다. shape와 local OCR 내부의 visible-range, periodic count, colored/monochrome/x-profile count가 이 context를 공유해 동일 probe region을 최대 5회 계산하던 경로를 1회로 줄였다.
- OCR과 shape 사이 decoded image 자체 공유는 약 1.77ms 절감에 비해 extractor 계약과 image lifetime을 넓히는 비용이 커 도입하지 않았다.
- candle-count와 shape-bucketing 순수 알고리즘에 명시적 package API를 만들고 runtime failure 주입 seam을 추가해 이미지 테스트의 private helper 직접 접근 8건을 제거했다.
- 4-A/4-B 후속 집중 검증: `139 passed`
- 4-B image/OCR/service 집중 검증: `119 passed`
- 이번 묶음 이후 전체 suite: `253 passed, 1 skipped`
- 캔들 수 미확정·이미지 재첨부 집중 검증: `83 passed`
- 확정된 추출 실패 정책 반영 후 전체 suite: `256 passed, 1 skipped`
- colored/monochrome/fallback 경로가 같은 가격 곡선을 사용하도록 통합했다.
- 큰 조건문을 bucket 선택 helper로 분리해 새 모듈 전체에서 추정 분기 복잡도 15 이상 함수가 남지 않도록 했다.
- candle count와 interval duration 중복 구현을 제거했다.

검증: 8MiB·pixel·한 변 제한과 413 code, 품질 0.34 중단/0.35 허용, 48개 probe 없는 캔들 수 미확정 거절, 이미지 재첨부 응답 계약, tail patch 보존, 저신뢰 OCR 미확정, engine 재사용과 오류 변환, 예상 밖 runtime 실패 변환, 실제 region과 fallback telemetry 구분, debug 경로 고유성, 추출 경로별 normalization 동등성을 확인했다.

- 구조 보강 집중 테스트: `25 passed`
- 4단계 누적 전체 테스트: `243 passed, 1 skipped`

관련 테스트: [test_image_input.py](../../../tests/test_image_input.py), [test_shape_quality.py](../../../tests/test_shape_quality.py), [test_shape_normalization.py](../../../tests/test_shape_normalization.py), [test_ocr_runtime.py](../../../tests/test_ocr_runtime.py), [test_chart_metadata_ocr.py](../../../tests/test_chart_metadata_ocr.py), [test_analysis_search.py](../../../tests/test_analysis_search.py)

## 9. 4-A 후속: 후보 무결성과 결정적 랭킹

첫 번째 4-A 구현 묶음으로 현재 동작을 다음과 같이 강화했다.

- `CandidateSegment`는 지원하는 fixed window만 허용하고 candle 개수가 `window_size`와 정확히 같아야 한다. candle open time은 후보 시작 경계에서 출발해 선언된 interval 간격으로 연속돼야 한다.
- PostgreSQL 후보 candle batch 조회는 개수가 부족하거나 시간 간격이 끊긴 window를 제외하고, 요청 ID와 제외 개수를 구조화된 로그로 남긴다.
- 후보 순서는 결정적이다. distance가 같으면 요청 interval을 먼저 두고 안정적인 identity/time 키를 사용한다. 최종 score와 distance까지 같으면 repository에서 확정한 순서를 보존한다.
- reranking은 feature version, window size, dimension이 다르면 짧은 vector나 component에 맞춰 자르지 않고 명시적으로 거절한다.
- candle component stride는 `PER_CANDLE_FEATURE_COUNT`를 사용하고, raw volume/volatility series는 엄격 비교 전에 의도적으로 resample한다.
- `quote_volume`은 누락(`None`)과 실제 0을 구분한다. quote volume이 없으면 단위가 다른 base volume으로 대체하지 않고 quote-volume metadata와 점수를 비활성화한다.
- PostgreSQL row 변환은 quote-volume `NULL`을 보존하고 development fixture는 명시적인 quote-volume 값을 제공한다.

완전·불완전 PostgreSQL 후보 window, 요청 interval tie 우선순위, feature window/version 불일치, 완전 동점, quote volume 누락과 실제 0 경로의 회귀 테스트를 추가했다.

- domain/candidate/ranking 집중 검증: `34 passed`
- tie 정책 보정 후 candidate/ranking/API/progressive 검증: `84 passed, 1 skipped`
- 이번 묶음 이후 전체 suite: `249 passed, 1 skipped`

4-A 후속에서 edge case 의미를 대조한 결과 `clamp`와 선형 `slope`는 완전히 같아 [numeric.py](../../../app/shared/numeric.py)로 중앙화했다. min-max normalize는 candle feature 경로가 빈 입력을 거절하고 ranking 경로는 빈 목록을 반환하므로 의미가 달라 별도 구현을 유지한다. 활성 backend가 `local_ocr`와 heuristic인 동안 OpenAI intent 문구 변경은 명시적으로 보류한다.

## 10. 5단계 서비스 계층 검수 및 구현

이전 세션의 서비스 계층 검수에서 아래 항목을 발견했다. 현재 상태는 대화 내용을 그대로 옮기지 않고 2026-08-24 실제 저장소와 다시 대조했다.

### 발견 문제

| 위험도 | 문제 | 영향 |
| --- | --- | --- |
| 높음 | API route가 요청마다 `create_analysis_service()`로 service/repository/provider 전체 graph를 재생성 | repository cache와 연결 재사용 가능한 provider 자원이 요청 간 유지되지 않아 설정 비용과 lifecycle 불일치가 커짐 |
| 높음 | progressive `/results`가 DB query candle 재조회 실패를 빈 목록으로 묵살 | DB 장애가 rerank 일부가 0인 잘못된 정상 응답으로 위장될 수 있음 |
| 높음 | metadata provider, market-symbol 저장소, ranking의 예상 가능한 실패가 domain/HTTP 경계에서 불일치 | 예측 가능한 운영 실패가 분류되지 않은 HTTP 500 또는 서로 다른 domain 상태가 될 수 있음 |
| 높음 | integrated/progressive에 후보 조회, 빈 결과, 오류 변환, reranking 흐름이 중복 | 두 공개 flow의 검색·실패 의미가 서로 다르게 회귀할 수 있음 |
| 중간 | 필수 scope 검증이 DB/image query preparation 뒤에 실행 | 결국 거절할 요청이 OCR, feature 추출과 DB 조회 자원을 먼저 소비할 수 있음 |
| 중간 | backend/provider 구성 오류가 앱 시작이 아니라 첫 요청에서 노출 | 잘못된 배포가 시작 성공으로 보인 뒤 트래픽을 받은 다음 실패할 수 있음 |
| 중간 | image tail patch가 point 수만 보고 shape quality를 강제하지 않음 | 낮은 신뢰도의 image evidence가 신뢰할 수 있는 DB 입력을 대체하거나 연장할 수 있음 |
| 중간 | 전체 DB/image min-max mapping이 tail splice 가격 연속성을 보장하지 않음 | 첫 image 추가 point가 마지막 authoritative DB point에서 부자연스럽게 급변할 수 있음 |
| 중간 | quote/market 우선순위, interval duration, option mapping 정책이 중복 | 한쪽 복사본만 바뀌면 동일 요청이 경로별로 다르게 해석될 수 있음 |
| 낮음 | `_backend_warnings()`가 실제 `list[WarningMessage]`와 다른 `list[str]` 타입을 선언하고 관련 helper 타입이 누락 | 정적 분석과 리팩터링이 잘못된 interface 전제를 사용할 수 있음 |
| 낮음 | `AnalysisService`가 9개 의존성과 요청 해석, source 선택, fallback, 검색, 응답 변환을 모두 담당 | 한 class의 변경 이유가 너무 많아 회귀 범위가 넓고 격리 테스트가 어려움 |

### 구현한 개선

정책 결정이 필요 없는 첫 5단계 묶음으로 요청마다 service/provider/repository 객체 graph를 만들던 구조를 제거했다.

- `create_app()`이 application lifecycle resource와 같은 검증된 `Settings` 및 공유 OpenAI client로 `AnalysisService`를 한 번 구성한다.
- service를 `app.state`에 저장하고 integrated/progressive 모든 route가 요청마다 factory를 호출하는 대신 같은 instance를 조회한다.
- repository/provider 구성 오류가 첫 검색 요청이 아니라 application 생성 시 드러난다.
- repository 내부 cache와 향후 재사용 pool이 요청 간 유지될 수 있다.
- `_backend_warnings()` 반환 타입을 실제 값과 같은 `list[WarningMessage]`로 수정했다.

- lifecycle/API/progressive 집중 검증: `88 passed, 1 skipped`
- 이번 묶음 이후 전체 suite: `254 passed, 1 skipped`

두 번째 5단계 묶음에서는 프로그래밍 오류를 숨기지 않으면서 예상 가능한 서비스 실패를 명시적으로 변환했다.

- typed metadata provider 실패는 `status=failed`, `metadata_extraction_failed`를 반환한다. metadata extractor warning은 완전한 구조화 fallback이 남지 않았을 때만 치명적이며, 요청/파일명 metadata가 충분하면 warning을 보존하고 계속한다.
- market symbol 저장소 실패는 분류되지 않은 500 대신 `market_symbol_lookup_failed`를 반환한다.
- progressive `/results`는 query candle 재조회의 `RepositoryError`를 더는 빈 목록으로 바꾸지 않고 `status=failed`, `market_data_lookup_failed`를 반환한다.
- integrated와 progressive의 예상 가능한 `RankingDataError`는 `status=failed`, `ranking_failed`를 반환한다.
- metadata, repository, ranking의 예상 밖 `RuntimeError`는 운영 실패로 잘못 분류하지 않고 계속 전파한다.

- 구조화 실패/API/progressive 집중 검증: `83 passed, 1 skipped`
- 이번 묶음 이후 전체 suite: `266 passed, 1 skipped`

세 번째 5단계 묶음에서는 integrated/progressive에 중복되어 있던 후보 검색 실행 흐름을 제거했다.

- `SearchExecutionService`가 후보 조회, feature table 및 저장소 실패 변환, 빈 후보 처리, lazy query candle 로딩, reranking과 최종 `top_k` 절단을 담당한다.
- integrated와 progressive는 각 경계에 필요한 입력을 준비하고 같은 내부 실행 결과를 각 응답 schema로 변환한다.
- 외부 의미는 그대로 유지한다. integrated의 결과 없음은 top-level `not_found`, progressive는 기존 계약인 top-level `ok`, `result_set.status=not_found`다.
- lazy query candle 로딩으로 기존 candidate-first 오류 우선순위를 보존하며, 후보 조회가 이미 실패하거나 비어 있으면 reranking 입력을 불필요하게 읽지 않는다.

- 공통 실행/API/progressive 집중 검증: `90 passed, 1 skipped`
- 이번 묶음 이후 전체 suite: `273 passed, 1 skipped`

네 번째 5단계 묶음에서는 scope를 조기에 검증하고 공통 정책 mapping을 중앙화했으며 서비스 orchestrator를 책임별로 분리했다.

- integrated 검색과 progressive `/input-pattern`은 metadata, intent, catalog 해석 직후이면서 market candle 조회와 이미지 feature 추출 전 필수 scope를 검증한다. 이미지·prompt·파일명·catalog가 필수 scope 값을 채울 수 있으므로 metadata 해석 자체는 이 검증보다 먼저 유지한다.
- [SearchRequestResolver](../../../app/application/request.py)가 metadata 추출, intent 반영, 요청 검증과 market symbol 해석을 담당한다.
- [QueryPreparationService](../../../app/query_preparation/preparation.py)는 source resolution과 feature assembly를 조정하는 façade다.
- [QuerySourceResolver](../../../app/query_preparation/source.py)가 DB/image query source 선택, coverage 판정, fallback과 tail patch source 준비를 담당한다. [QueryFeatureAssembler](../../../app/query_preparation/assembly.py)는 fixed-window feature 생성, hybrid tail 정렬, confidence 계산과 frontend price-level projection을 담당한다.
- [SearchExecutionService](../../../app/similarity_search/execution.py)는 후보 조회와 reranking을 계속 담당하고, [SearchResponseMapper](../../../app/application/responses.py)가 외부 응답 조립을 담당한다.
- [search_options.py](../../../app/search_intent/options.py)는 integrated/progressive가 하나의 `SearchOptions` builder와 scope 규칙을 공유하게 한다. [market_policy.py](../../../app/market_data/policy.py)는 quote asset 및 market type 우선순위의 단일 출처이며 interval duration은 계속 `market_data/intervals.py`에 중앙화되어 있다.
- `AnalysisService`는 얇은 흐름 coordinator가 됐다. Source resolution과 feature assembly 동작은 각 책임 component를 직접 테스트하고, `QueryPreparationService`에는 façade 조정에 집중한 테스트만 둔다. 임시 private 호환 위임 메서드는 제거했다.

- 서비스 분리/정책/API 집중 검증: `97 passed`
- 이번 묶음 이후 전체 suite: `275 passed, 1 skipped`

다섯 번째이자 마지막 5단계 묶음에서는 authoritative DB point를 다시 쓰지 않으면서 image tail 접합의 가격 연속성을 보장했다.

- tail patch는 모든 누락 point뿐 아니라 누락 구간 직전 image point 1개도 요구한다.
- 직전 point를 마지막 DB feature point에 맞추고, 직전 point 대비 누락 image point의 가격 차이를 image 가격 범위에서 DB 가격 범위로 scale한다. 이 방식으로 첫 누락 구간과 이후 tail 움직임을 보존한다.
- DB에서 만든 모든 feature point는 변경하지 않고 누락 image point만 뒤에 추가한다. flat range는 마지막 DB 가격에 고정하되 body, wick, volume ratio는 그대로 유지한다.
- tail 접합/integrated 검색 집중 검증: `61 passed`
- 5단계 완료 후 전체 suite: `277 passed, 1 skipped`

현재 처리 상태: 5단계 발견 사항은 모두 해결했다. PostgreSQL pool도 앞선 기반 계층 후속 보완에서 구현을 완료했다.

## 11. 6단계: API와 앱 조립

### 발견 문제

| 위험도 | 문제 | 영향 |
| --- | --- | --- |
| 높음 | multipart가 전체 body를 buffering하고 제한 없이 image를 다시 읽음 | 큰 upload가 메모리 사용을 중복시키고 worker 자원을 장시간 점유할 수 있음 |
| 높음 | 문서는 JPEG/PNG를 명시하지만 MIME, magic bytes와 최대 크기를 검증하지 않음 | 지원하지 않거나 위장한 파일이 비용이 큰 image/OCR 처리까지 도달할 수 있음 |
| 높음 | readiness가 database만 확인하고 설정된 Redis 연결을 검증하지 않음 | idempotency를 수행할 수 없는 instance로 트래픽이 전달될 수 있음 |
| 중간 | 수동 fallback parser가 raw boundary split을 사용 | multipart edge case와 binary 내부 boundary 유사 byte로 정확성·유지보수 위험이 생김 |
| 중간 | multipart parser 오류를 빈 form으로 대체 | malformed 요청의 실제 원인이 사라지고 잘못된 missing-part 오류가 반환될 수 있음 |
| 중간 | progressive route가 response model 검증 없이 raw JSON을 반환 | 새 응답 또는 cache payload가 선언된 endpoint 계약을 우회할 수 있음 |
| 중간 | browser가 Python을 직접 호출하지 않는데 CORS credential을 항상 허용 | 내부 서비스에 불필요한 browser 공격 표면과 설정 부담이 남음 |
| 낮음 | health/readiness typed model이 없고 application version 출처가 둘 | 운영 응답 drift와 version 불일치를 발견하지 못할 수 있음 |

### 구현한 개선

- raw body buffering과 수동 호환 parser를 제거하고 Starlette 표준 streaming multipart parser를 사용한다. `Content-Length`가 없어도 request stream, request JSON part와 image part에 독립 상한을 적용한다.
- PNG/JPEG magic bytes를 실제 format 기준으로 삼아 unsupported format과 명시적 MIME 불일치를 거절하고 byte·pixel·한 변 제한을 유지한다.
- 설정된 PostgreSQL과 Redis 의존성 모두에 실제 연결 검사를 수행하며 하나라도 사용할 수 없으면 readiness가 `503`을 반환한다.
- 새로 생성한 progressive JSON과 idempotency cache JSON을 모두 endpoint response model로 검증한 뒤 byte가 안정적인 raw JSON을 반환한다.
- browser가 이 Spring 내부 서비스를 직접 호출하지 않으므로 CORS middleware와 설정을 제거했다. CQRS는 이 경계와 무관하다.
- health/readiness typed model을 추가하고 `app.__version__`을 package/application version의 단일 출처로 만들었다.

현재 처리 상태: 6단계 발견 사항은 모두 해결했다. 비표준 multipart 호환 경로는 의도적으로 지원하지 않으며 표준 Spring multipart 요청은 계속 지원한다. 6단계 전체 suite 검증 결과는 `290 passed, 1 skipped`다.


## 12. 누적 변경 파일 지도

| 영역 | 주요 변경 |
| --- | --- |
| API | app-scoped service 조회, trace ID, 표준 bounded multipart parsing, 엄격한 JPEG/PNG 검증, typed health/readiness, browser CORS 제거 |
| Schema | strict contract, 시간·범위·차원·result limit 검증 |
| Domain | 도메인 불변식, 정확한 후보 window, quote volume 누락 구분, 공통 interval/result 정책 |
| Core | 설정 검증, canonical hash, 동시성 및 60초 deadline |
| Clients | OpenAI 연결 재사용, typed error, response 검증 |
| Repositories | 앱 범위 PostgreSQL pool, PostgreSQL/Redis timeout, read-only, row limit, 정확한 source-market identity, 구조적 계약, 완전한 window 필터링, safe error/logging |
| Services | 얇은 `AnalysisService` orchestration, 분리된 request/query/execution/response 컴포넌트, 중앙화한 scope/options mapping, typed failure, 공통 client 주입, 이미지 보완 요청 응답 |
| Features | OCR/image runtime 경계, region telemetry, 임의 count fallback 제거, image/mask/count/normalization/quality 책임 분리 |
| App lifecycle | AnalysisService 구성, PostgreSQL/OpenAI/Redis lifespan resource 관리, 동일 공유 연결 기반 전체 의존성 readiness 검사 |
| Scripts | smoke script를 확정된 `top_k` 계약과 요청 형식에 동기화 |
| Tests | 계약, provider, DB, Redis readiness, OCR, 후보 무결성, 결정적 랭킹, multipart/image 검증, progressive cache 응답 검증과 normalization 회귀 추가 |
| Documents | API, core, pipeline, progressive Spring, operations, 리팩토링 기록 영문·한글 동기화 |

## 13. 누적 검증 및 실행 확인

- 전체 suite: `.\.venv\Scripts\python.exe -m pytest -q`
- 결과: `319 passed, 1 skipped, 1 warning`
- warning은 기존 pytest cache 디렉터리 권한 경고이며 제품 코드 실패가 아니다.
- `git diff --check`: whitespace 오류 없음. Windows 작업 트리의 CRLF→LF 안내만 존재한다.
- 수정·신규 Python 모듈 compile 확인
- 2026-08-24 로컬 Uvicorn 기동 확인
  - `GET /api/v1/health`: `200`, `status=ok`, 단일 package/application version 포함
  - `GET /api/v1/health/readiness`: 설정된 PostgreSQL과 Redis가 모두 연결 가능할 때만 `200`

자동 테스트에서 OpenAI 유료 호출은 사용하지 않았고 provider는 fake/mock으로 검증했다. 실제 Redis multi-process 검증 등 환경 의존 테스트는 opt-in을 유지한다.

## 14. 후속 처리 상태

### 최종 검색 계약 강화 완료

- 완료: 불완전한 candle window를 제외한 뒤 유효한 `top_k * 10` 후보 목표값을 채우거나 소진될 때까지 결정적인 ranking feature page를 계속 조회한다.
- 완료: 잘못된 source·candidate DB candle row를 typed `RepositoryInvalidResponse`로 변환해 예상 가능한 외부 데이터 결함이 raw HTTP 500이 되지 않게 한다.
- 완료: `AnalysisService` private 호환 delegation 두 개를 제거하고 source resolution과 feature assembly를 분리하며 각 책임 component를 집중 테스트 대상으로 삼는다.
- 완료: backend integration, 구현 상태, handoff, API, pipeline, progressive, 운영, 환경변수 기준 문서를 리팩토링된 코드와 동기화한다.

### 4-A 낮은 우선순위 후속 완료

- 완료: 동일한 `clamp`와 선형 `slope`를 공통 수치 모듈로 옮겼다.
- 의도적 유지: min-max normalize는 빈 입력 계약이 달라 합치지 않는다.

현재 runtime 설정이 metadata `local_ocr` 및 heuristic intent resolution을 사용하므로 비활성 OpenAI prompt/client 구현은 범위에서 제외한다.

### 4-B 이미지/OCR 후속 완료

- 완료: decode와 region 상대 비용을 측정하고, 비용이 큰 region·mask·count 전처리만 decoded image 범위에서 lazy 공유한다.
- 완료: 이미지 테스트의 private helper 직접 접근을 명시적 package API와 runtime 주입 seam으로 교체했다.

### 1~3단계 후속 보완

- 완료: 원본 candle 조회가 확정 exchange와 market type을 요구하며 integrated/progressive 경로가 해당 identity를 보존한다.
- 완료: 빈 논리 요청 식별자를 거절한다.
- 완료: repository 경계를 구조적 `Protocol` 계약으로 바꾸고 PostgreSQL market-symbol/identity 직접 회귀 테스트를 추가했다.
- 완료: `APP_ENV`를 `local`, `test`, `development`, `staging`, `production`과 세 alias로 제한하고 알 수 없는 값은 시작 시 거절한다.
- 완료: 프로세스별 PostgreSQL pool을 최소 1, 최대 `SEARCH_MAX_CONCURRENCY` 기본값과 5초 획득 timeout으로 구성하고 lifespan·readiness에 연결했다.
- 활성 backend가 local OCR과 heuristic인 동안 비활성 OpenAI 구현과 prompt 변경을 계속 보류한다.

## 15. 문서 갱신 규칙

- 완료된 6단계 동작을 영문·한글 API, pipeline, 운영 문서와 계속 동기화한다.
- 정책 논의가 끝나면 결정값과 이유를 4절에 기록한다.
- 최종 테스트·script·문서 검수의 실제 수정, 테스트 파일과 정확한 검증 결과를 기록한다.
- 실행하지 않은 작업을 완료로 표시하지 않는다.
- API/파이프라인/운영 동작이 달라지면 기존 영문·한글 authoritative 문서도 함께 수정한다.
- 최종 완료 시 브랜치, commit 여부, 전체 test 결과와 남은 운영 과제를 갱신한다.
