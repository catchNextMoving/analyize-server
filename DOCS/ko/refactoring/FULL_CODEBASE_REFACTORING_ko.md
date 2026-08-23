# 전체 코드베이스 리팩터링 검수 및 진행 기록

영문 문서: [Full Codebase Refactoring Audit and Progress Record](../../eng/refactoring/FULL_CODEBASE_REFACTORING.md)

## 1. 문서 목적과 현재 상태

이 문서는 Search Engine Server 전 범위의 유지보수성 및 코드 품질 검수 기록이다. 최초 검수 계획, 단계별 발견 문제, 정책 결정, 실제 구현, 검증 결과와 남은 작업을 한곳에서 추적한다. 일반 기능 문서는 현재 동작과 계약을 설명하고, 이 문서는 그 동작에 도달한 리팩터링 판단과 진행 상태를 설명한다.

| 항목 | 현재 값 |
| --- | --- |
| 프로젝트 | `catchnexttrading` / `analyze` |
| 서비스 | Search Engine Server |
| 작업 브랜치 | `refactor/search-contract-hardening` |
| 진행 상태 | 6단계 중 4단계 완료 |
| 완료 단계 | API 계약, 기반 계층, 실행 오케스트레이션, 이미지·OCR·형상 추출 |
| 다음 단계 | 후보 검색·유사도 계산·랭킹 품질 검수 |
| 최근 전체 검증 | `243 passed, 1 skipped` |
| 최종 수정일 | 2026-08-24 |

현재 변경은 로컬 작업 트리에 있으며 아직 커밋하거나 원격 저장소에 푸시하지 않았다.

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

검수 순서는 외부 입력에서 내부 기반 계층과 실행 흐름을 거쳐 검색 알고리즘으로 들어가도록 정했다. 앞 단계의 계약과 불변식이 안정돼야 뒤 단계의 품질 판단을 신뢰할 수 있기 때문이다.

| 단계 | 검수 범위 | 순서 선정 이유 | 상태 |
| --- | --- | --- | --- |
| 1 | `app/api`, `app/schemas`, 외부 계약과 도메인 입력 불변식 | 잘못된 입력과 계약 불일치를 먼저 차단해 내부 전제를 안정화 | 완료 |
| 2 | `app/core`, `app/clients`, `app/repositories`, 설정과 외부 I/O | 모든 서비스가 의존하는 timeout, 오류 경계, 연결 정책 정비 | 완료 |
| 3 | `app/services`, 동시성, 요청 수명주기, progressive/idempotency 연결 | 기반 정책을 전체 검색 흐름에 일관되게 적용 | 완료 |
| 4 | 이미지 입력, OCR, 차트 영역·캔들 형상 추출 | 비용이 크고 검색 품질을 직접 좌우하는 전처리 실패 기준 확정 | 완료 |
| 5 | `app/search`, 후보 조회, 유사도 계산, reranking | 입력·실행 경계 안정 후 알고리즘 정확도·성능·결정성 검수 | 예정 |
| 6 | 전체 통합, 운영성, 문서, 죽은 코드와 잔여 품질 문제 | 단계별 변경 통합 검증과 배포 전 잔여 위험 제거 | 예정 |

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
| 중간 | domain candle/window/candidate 생성 불변식 부족 | 오류가 검색 후반까지 지연 |
| 낮음 | 외부 schema와 내부 dataclass가 모두 `CandidateListing` | 객체 경계와 import가 불명확 |

### 구현한 개선

- 모든 외부 모델의 기반인 `ContractModel`에 `extra="forbid"`, `allow_inf_nan=False`를 적용했다.
- `top_k`를 `10/20/30`으로 제한하고 기본값 20을 유지했다.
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

주요 코드: [analysis.py](../../../app/schemas/analysis.py), [models.py](../../../app/domain/models.py), [canonical.py](../../../app/core/canonical.py), [search_intent.py](../../../app/features/search_intent.py)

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
| 중간 | backend, timeout 관계, timezone 등 설정 검증 부족 | 잘못된 배포 설정을 첫 요청까지 발견하지 못함 |
| 중간 | 설정 repr에 API key와 DB/Redis password 노출 가능 | 로그·디버깅 중 비밀정보 유출 가능성 |
| 중간 | production/local DB 변수 fallback 경계 불명확 | 환경 간 데이터 소스 혼선 |
| 중간 | Redis/PostgreSQL이 전체 검색 잔여 예산을 알지 못함 | 상위 요청 이후에도 I/O 지속 가능성 |
| 낮음 | interval duration mapping 중복 | 새 interval 변경 시 경로 불일치 |

### 구현한 개선

- `Settings.__post_init__`에서 backend, CORS, prefix, timezone, timeout, ratio, TTL과 자원 한도를 검증한다.
- OpenAI timeout은 60초 전체 예산보다 작게, idempotency in-progress TTL은 최소 60초로 제한했다.
- 비밀 설정을 `repr=False`로 만들고 빈 문자열과 local/production DB 변수 우선순위를 정규화했다.
- [external_io.py](../../../app/external_io.py)에 provider/repository timeout, unavailable, invalid response, result-limit 오류 계층을 만들었다.
- 앱 전체에서 재사용하는 [OpenAIClient](../../../app/clients/openai_client.py)를 만들고 lifespan에서 열고 닫는다.
- OpenAI empty text, invalid JSON, non-object payload를 `ProviderInvalidResponse`로 변환한다.
- PostgreSQL은 read-only로 연결하고 connect/query timeout을 전체 잔여 예산에 맞춘다.
- DB driver 오류는 `RepositoryTimeout` 또는 `RepositoryUnavailable`로 변환한다.
- 원본 candle query에 `DATABASE_MAX_SOURCE_CANDLES + 1` limit을 적용하고 기본 3000개 초과를 명시적으로 실패시킨다.
- Redis command 전에 잔여 예산을 확인하고 idempotency 장애를 구조화 로그로 기록한다.
- 시간봉 길이 계산을 [intervals.py](../../../app/domain/intervals.py)로 통합했다.

주요 코드: [config.py](../../../app/core/config.py), [openai_client.py](../../../app/clients/openai_client.py), [postgres.py](../../../app/repositories/postgres.py), [redis.py](../../../app/repositories/redis.py), [market_data.py](../../../app/repositories/market_data.py)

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

주요 코드: [concurrency.py](../../../app/core/concurrency.py), [deadline.py](../../../app/core/deadline.py), [main.py](../../../app/main.py), [analysis.py](../../../app/api/analysis.py), [analysis_service.py](../../../app/services/analysis_service.py)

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

- multipart를 읽기 전 `Content-Length`, 읽은 뒤 실제 body 크기를 모두 검사한다.
- image part 최대 8 MiB, multipart overhead 1 MiB를 적용한다.
- PNG/JPEG header에서 decode 전 크기를 읽고 12,000,000 pixel 또는 한 변 4096px 초과를 차단한다.
- 크기 위반은 `413`과 `MULTIPART_BODY_TOO_LARGE`, `IMAGE_TOO_LARGE`, `IMAGE_DIMENSIONS_TOO_LARGE` 중 해당 code를 반환한다.
- 프론트엔드와 Spring의 8MiB 정책을 신뢰하되 내부 경계의 방어 검증은 유지한다.

#### 저품질 이미지 중단

- 품질 정책을 [shape_quality.py](../../../app/features/shape_quality.py)에 단일 정의했다.
- `quality_score < 0.35` 또는 chart region 미검출이면 `is_usable=False`다.
- 전체 image fallback은 후보 검색을 하지 않고 `needs_clarification`, `missing_fields=["image"]`, `low_image_quality`와 `이미지 품질이 저조합니다. 다른 이미지를 선택해 주세요.`를 반환한다.
- tail patch가 저품질이면 patch만 건너뛰고 사용 가능한 DB source를 유지한다.

#### OCR 신뢰도와 자원 수명

- local OCR confidence가 임계값 미만이면 OCR-only symbol, interval, date range, asset/instrument/product와 candle count를 확정하지 않는다.
- Spring이 명시한 구조화 metadata는 보존하며 hybrid backend에서는 OpenAI fallback이 실행될 수 있다.
- RapidOCR engine은 lazy singleton으로 재사용하고 초기화 lock과 inference lock을 분리했다.
- inference lock 대기는 전체 검색 잔여 예산으로 제한한다.
- dependency/실행 실패를 `OcrRuntimeError`로 변환하고 사용자 warning은 안전한 고정 문구만 사용한다.
- debug crop은 요청별 `ocr-{uuid}` 디렉터리에 쓰고 파일 쓰기 성공 여부를 확인한다.

#### 책임 분리와 계산 일관성

1차 분리 후에도 약 1194줄과 여러 책임이 남아 있어 2026-08-24에 구조 보강을 수행했다. 최종적으로 `chart_shape.py`는 약 1715줄에서 218줄의 공개 facade 및 orchestration 모듈로 축소했다.

| 모듈 | 책임 | 규모 |
| --- | --- | --- |
| [chart_shape.py](../../../app/features/chart_shape.py) | image decode, 전략 순서, window 선택, 품질 계산과 공개 API | 약 218줄 |
| [candle_detection.py](../../../app/features/candle_detection.py) | 공통 color detection 준비, mask 충분성, monochrome foreground | 약 109줄 |
| [image_candle_count.py](../../../app/features/image_candle_count.py) | colored·monochrome·x-profile·periodic candle 수와 visible x-range | 약 366줄 |
| [shape_sampling.py](../../../app/features/shape_sampling.py) | binned sampling, point model, bucket·outlier·보간·정규화 | 약 582줄 |
| [shape_fallbacks.py](../../../app/features/shape_fallbacks.py) | legacy colored 및 monochrome fallback 전략 | 약 345줄 |
| [candle_masks.py](../../../app/features/candle_masks.py) | 색상 후보, polarity, component·overlay 정리와 명시적 package API | 약 422줄 |
| [candle_count.py](../../../app/features/candle_count.py) | pixel·badge·시간축 candle 수 evidence 병합 정책 | 약 101줄 |
| [shape_normalization.py](../../../app/features/shape_normalization.py) | feature point 보간과 공통 image 가격 곡선 | 약 110줄 |
| [shape_quality.py](../../../app/features/shape_quality.py) | 품질 임계값, 결과 사용 가능 여부, 안내문 | 약 32줄 |

- `chart_shape.py`의 mask private helper 20여 개 재노출을 제거하고 `candle_masks.py`에 작은 명시적 package API를 만들었다.
- OCR과 단위 테스트는 facade의 private 구현이 아니라 실제 소유 모듈을 직접 사용하도록 변경했다.
- shape point 보간도 feature point 보간과 같이 선형 이웃 순회로 바꿨다.
- colored/monochrome/fallback 경로가 같은 가격 곡선을 사용하도록 통합했다.
- 큰 조건문을 bucket 선택 helper로 분리해 새 모듈 전체에서 추정 분기 복잡도 15 이상 함수가 남지 않도록 했다.
- candle count와 interval duration 중복 구현을 제거했다.

검증: 8MiB·pixel·한 변 제한과 413 code, 품질 0.34 중단/0.35 허용, tail patch 보존, 저신뢰 OCR 미확정, engine 재사용과 오류 변환, debug 경로 고유성, 추출 경로별 normalization 동등성을 추가했다.

- 구조 보강 집중 테스트: `25 passed`
- 4단계 누적 전체 테스트: `243 passed, 1 skipped`

관련 테스트: [test_image_input.py](../../../tests/test_image_input.py), [test_shape_quality.py](../../../tests/test_shape_quality.py), [test_shape_normalization.py](../../../tests/test_shape_normalization.py), [test_ocr_runtime.py](../../../tests/test_ocr_runtime.py), [test_chart_metadata_ocr.py](../../../tests/test_chart_metadata_ocr.py), [test_analysis_search.py](../../../tests/test_analysis_search.py)

## 9. 누적 변경 파일 지도

| 영역 | 주요 변경 |
| --- | --- |
| API | app-scoped service, trace ID, multipart/image 제한 |
| Schema | strict contract, 시간·범위·차원·result limit 검증 |
| Domain | 도메인 불변식, listing 이름 분리, 공통 interval/result 정책 |
| Core | 설정 검증, canonical hash, 동시성 및 60초 deadline |
| Clients | OpenAI 연결 재사용, typed error, response 검증 |
| Repositories | PostgreSQL/Redis timeout, read-only, row limit, safe error/logging |
| Services | typed failure, 공통 client 주입, 저품질 이미지 검색 중단 |
| Features | OCR runtime, image input, mask/count/normalization/quality 책임 분리 |
| App lifecycle | OpenAI/Redis lifespan resource 관리 |
| Scripts | smoke script를 확정된 `top_k` 계약과 요청 형식에 동기화 |
| Tests | 계약, provider, DB, OCR, 이미지 제한·품질과 normalization 회귀 추가 |
| Documents | API, core, pipeline, progressive Spring, operations 영문·한글 동기화 |

## 10. 누적 검증 및 실행 확인

- 전체 suite: `.\.venv\Scripts\python.exe -m pytest -q`
- 결과: `243 passed, 1 skipped, 1 warning`
- warning은 기존 pytest cache 디렉터리 권한 경고이며 제품 코드 실패가 아니다.
- `git diff --check`: whitespace 오류 없음. Windows 작업 트리의 CRLF→LF 안내만 존재한다.
- 수정·신규 Python 모듈 compile 확인
- 2026-08-24 로컬 Uvicorn 기동 확인
  - `GET /api/v1/health`: `200`, `status=ok`
  - `GET /api/v1/health/readiness`: `200`, `database=ok`

자동 테스트에서 OpenAI 유료 호출은 사용하지 않았고 provider는 fake/mock으로 검증했다. 실제 Redis multi-process 검증 등 환경 의존 테스트는 opt-in을 유지한다.

## 11. 남은 단계

### 5단계: 후보 검색, 유사도, 랭킹

아직 구현하지 않았다.

1. `app/search`, candidate repository query, similarity와 reranking 경로를 검수한다.
2. score 범위·방향, tie 처리, 결정성, candidate deduplication을 확인한다.
3. 모든 경로의 후보 수가 `top_k * 10`, 최종 결과가 `top_k` 이하인지 검증한다.
4. vector 차원·feature version 불일치, 빈 후보, 비유한 점수와 부분 metadata 처리를 점검한다.
5. 반복 계산, N+1 query, 대형 list 복사와 정렬 비용을 확인한다.
6. 발견 문제를 위험도순으로 보고하고 필요한 정책만 논의한 후 수정·회귀 검증한다.

### 6단계: 통합 및 최종 품질 검수

아직 구현하지 않았다.

- integrated와 progressive endpoint의 동등성 및 호환성
- idempotency, cancellation, timeout, readiness와 shutdown 조합
- logging/observability 누락 stage와 민감정보 여부
- 죽은 helper, 미사용 import, 중복 상수와 obsolete compatibility branch
- 실제 응답 크기와 대표 production data 운영 측정
- 영문·한글 문서와 `.env.example` 최종 대조
- 전체 suite, `git diff --check`, 최종 diff 수동 검토

## 12. 문서 갱신 규칙

- 5·6단계는 착수 전 발견 문제와 권장안을 이 문서에 추가한다.
- 정책 논의가 끝나면 결정값과 이유를 4절에 기록한다.
- 구현 후 실제 수정, 테스트 파일과 정확한 검증 결과를 해당 단계에 추가한다.
- 실행하지 않은 작업을 완료로 표시하지 않는다.
- API/파이프라인/운영 동작이 달라지면 기존 영문·한글 authoritative 문서도 함께 수정한다.
- 최종 완료 시 브랜치, commit 여부, 전체 test 결과와 남은 운영 과제를 갱신한다.
