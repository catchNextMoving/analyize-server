# 검색서버 설정

검색서버의 환경 설정, 의존성 연결, 동시 실행과 입력 제한을 관리한다.
[서버 실행·종료](SERVER_OPERATIONS_ko.md), [모니터링 설정](../monitoring/CONFIGURATION_ko.md).

[영문 대응 문서](../../eng/search-engine/SERVER_CONFIGURATION.md).

## 1. 설정 로딩과 시작 검증

설정은 애플리케이션 생성 시 한 번 읽는다. `APP_ENV`는 `local`, `test`, `development`, `staging`, `production`을 허용하며 `dev`, `stage`, `prod`는 각각 정식 이름으로 정규화하고 그 외 값은 시작 시 거절한다. staging과 production은 production DB 변수 우선순위를 사용하며 repository backend가 `auto`이면 database URL을 필수로 요구한다. 잘못된 backend 이름, API prefix, IANA timezone, 수치 범위와 활성 의존성의 필수 설정 누락도 첫 검색 요청이 아니라 서버 시작 단계에서 실패한다. 활성 `postgres` backend에는 database URL이 필요하고, 활성 `openai` backend에는 `OPENAI_API_KEY`가 필요하다. Progressive 실행에는 Redis 연결 설정이 필요하며 사용할 수 없으면 HTTP 503으로 fail-closed된다. 예외 및 디버그 출력에 값이 노출되지 않도록 접속 URL과 자격 증명은 `Settings` 표현에서 제외한다. 활성화되지 않은 provider에는 자격 증명을 요구하지 않으며, OpenAI key가 없는 `hybrid` metadata 추출은 기존 local fallback을 계속 사용한다.

프로세스 환경 변수는 값이 명시적인 빈 문자열이어도 `.env`와 profile 파일보다 우선한다. 따라서 빈 값으로 상속된 선택 설정을 비활성화할 수 있지만, 활성 backend의 필수 설정이라면 시작 단계에서 실패한다. 테스트나 런타임 준비 코드가 의도적으로 환경 입력을 바꿀 때는 `clear_settings_cache()`로 설정 캐시를 초기화한다.

## 2. 검색 멱등성 Redis

Progressive `/input-pattern`, `/results`의 멱등성은 Spring Session/SSE Redis와 분리된 검색 전용 Redis를 사용한다. 로컬 개발은 개발자가 전용 Redis를 기동했을 때 `127.0.0.1:6380`을 사용한다. 중앙 운영 배포는 내부 주소 `search-redis:6379`의 `redis:8.2-alpine`을 사용하고 password와 AOF를 활성화한다. 자세한 계약은 [CENTRAL_DEPLOYMENT_ko.md](CENTRAL_DEPLOYMENT_ko.md)를 따른다.
각 Python 프로세스는 FastAPI lifespan 동안 하나의 Redis client와 connection pool을 생성하고 모든 멱등성 Lua 연산에서 재사용하며, 애플리케이션 종료 시 닫는다. claim, complete, release 명령마다 새 Redis client를 생성하고 닫지 않는다.

```dotenv
SEARCH_IDEMPOTENCY_REDIS_HOST=127.0.0.1
SEARCH_IDEMPOTENCY_REDIS_PORT=6380
SEARCH_IDEMPOTENCY_REDIS_PASSWORD=
SEARCH_IDEMPOTENCY_REDIS_DATABASE=0
SEARCH_IDEMPOTENCY_REDIS_CONNECT_TIMEOUT=2s
SEARCH_IDEMPOTENCY_REDIS_COMMAND_TIMEOUT=2s
SEARCH_IDEMPOTENCY_REDIS_SSL_ENABLED=false
SEARCH_IDEMPOTENCY_REDIS_KEY_PREFIX=weasel:chart-search:idempotency
SEARCH_IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS=60
SEARCH_IDEMPOTENCY_COMPLETED_TTL_SECONDS=3600
SEARCH_IDEMPOTENCY_RETRY_AFTER_SECONDS=5
```

모든 progressive 요청은 stage별 Idempotency-Key를 필수로 요구하고 Redis 멱등성을 사용한다. Redis가 설정되지 않았거나 연결·쓰기 오류가 발생하면 HTTP 503으로 fail-closed된다. Progressive V2 계약은 항상 활성화된다.

## 3. 검색 동시 실행과 시간 예산

**Uvicorn 워커**는 웹서버 OS 프로세스다. `SEARCH_MAX_CONCURRENCY`는 각 프로세스 안에서 동시에 실행할
블로킹 검색 작업 수이며 `SearchTaskRunner`가 AnyIO `CapacityLimiter`와 `to_thread.run_sync`로 제어한다.
두 설정은 서로 다르다. 저장소 Docker 명령에는 `--workers` 재정의가 없지만 환경변수로도 프로세스 수를
선택할 수 있으므로 이 명령만으로 실제 운영 프로세스 구성을 확인했다고 판단하지 않는다.

검색 동시 실행 기본값은 4다. 이 설정에서 독립 검색 단계 호출 10개가 한 프로세스에 도착하면 최대
4개를 함께 진행하고 나머지는 슬롯을 기다린다. Python 도착 전 메인서버의 대기열·거절 정책도 별도로
적용될 수 있다. 대기 시간은 기존 검색 작업의 60초 예산에 포함된다. 예산 소진은 기존의 deadline을
확인하는 I/O 경계에서 적용하며 모든 CPU 계산을 정확히 60초에 강제 종료한다는 뜻은 아니다.
요청이 몰린다고 웹서버 프로세스를 자동으로 늘리지는 않는다. 스레드의 동시 진행은 I/O를 겹칠 수 있지만
CPU 코어 수에 비례하는 계산 속도 향상을 보장하지 않는다.

검색 작업의 운영 시간 예산은 60초다. `OPENAI_REQUEST_TIMEOUT_SECONDS`는 1초 이상 59초 이하, `SEARCH_IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS`는 60초 이상이어야 하고, retry-after 값은 in-progress TTL보다 작아야 한다. 동기 검색 worker는 실제 작업을 중단하지 못하는 인위적인 비동기 wrapper timeout으로 강제 취소하지 않는다. worker가 시간 예산 안에 실제로 종료될 수 있도록 provider와 repository 작업에는 제한된 I/O timeout을 사용해야 한다.
요청 deadline은 worker가 동시성 slot을 기다리기 전에 시작하므로 queue 대기시간도 60초 예산에 포함한다. 각 OpenAI 호출과 PostgreSQL 작업은 남은 예산을 기준으로 timeout을 계산한다.

## 4. PostgreSQL 연결 풀과 조회 제한

각 Python 프로세스는 FastAPI lifespan 동안 PostgreSQL connection pool 하나를 소유하고 repository와 readiness가 함께 사용한다. pool 최소 크기 기본값은 1, 최대 크기는 `SEARCH_MAX_CONCURRENCY`, 획득 timeout은 5초이며 요청 잔여 시간보다 길게 기다리지 않는다. PostgreSQL session은 읽기 전용이며 statement timeout을 적용하고, 원본 차트 candle 조회는 설정 상한에 overflow 판정용 1행을 더한 수까지만 읽는다.

```dotenv
DATABASE_CONNECT_TIMEOUT_SECONDS=5
DATABASE_STATEMENT_TIMEOUT_SECONDS=20
DATABASE_POOL_MIN_SIZE=1
DATABASE_POOL_MAX_SIZE=4
DATABASE_POOL_ACQUIRE_TIMEOUT=5s
DATABASE_MAX_SOURCE_CANDLES=3000
```

`DATABASE_MAX_SOURCE_CANDLES`는 원본 차트 구간에서 읽는 candle 수만 제한한다. 과거 후보 수를 제어하는 설정이 아니다. 유효 과거 후보 목표값은 `top_k * 10`이며 최종 응답 수 10, 20, 30에 대해 완전한 후보 100, 200, 300개다. 불완전한 candle window를 제외하면 repository가 목표값을 채우기 위해 더 많은 feature row를 page 단위로 조회할 수 있다.

## 5. 이미지 입력 제한

```dotenv
SEARCH_MAX_IMAGE_BYTES=8388608
SEARCH_MAX_IMAGE_PIXELS=12000000
SEARCH_MAX_IMAGE_DIMENSION=4096
```

이미지 제한은 frontend 및 Spring의 공통 8 MiB 정책과 같으며 내부 검색 서버 경계에서도 다시 검증한다. `SEARCH_MAX_IMAGE_BYTES`는 환경별로 더 낮출 수 있지만 8 MiB를 초과할 수 없다. multipart 입력은 raw body 전체 복사 대신 표준 parser로 streaming하며 overhead도 1 MiB로 제한한다. OpenCV/OCR 작업 전에 PNG/JPEG magic, 명시된 MIME 일치 여부, pixel 수와 한 변 길이를 검증한다.

## 6. OpenAI 클라이언트와 실패 처리

OpenAI provider가 활성화되면 애플리케이션 lifespan 동안 SDK client 하나를 생성해 metadata와 intent 호출이 같은 HTTP connection pool을 공유하고 종료 시 닫는다. 예상 가능한 provider timeout, API 실패, 잘못된 구조화 응답은 구분된 오류로 변환한 뒤 문서화된 local fallback을 사용한다. 예상하지 못한 programming error는 숨기지 않는다. 안전한 실패 로그에는 `request_id`, 단계, 경과 시간, 오류 종류만 포함하고 자격 증명, 원본 prompt, image data는 기록하지 않는다.

## 7. 설정 기준표

설정 우선순위는 process environment, `.env.{APP_ENV}`, `.env`, code default 순이다. 명시적으로 빈 process 변수도 file 값을 덮어쓰며 선택 설정을 비활성화한다.

| 영역 | 변수와 현재 선택값 |
| --- | --- |
| Service | `APP_ENV`, `APP_NAME`, `API_PREFIX` |
| Repository | `SEARCH_REPOSITORY_BACKEND=auto\|memory\|postgres` |
| Database URL | local/test: `SEARCH_DATABASE_URL`, `DATABASE_URL`, `DB_LOCAL_URL`, `TEST_DB_URL`; staging/production: `SEARCH_DATABASE_URL`, `DATABASE_URL`, `DB_PROD_URL` |
| Database credential | `SEARCH_DATABASE_USERNAME`, `SEARCH_DATABASE_PASSWORD`, `DATABASE_USERNAME`, `DATABASE_PASSWORD`, `DB_LOCAL_USERNAME`, `DB_LOCAL_PASSWORD`, `DB_PROD_USERNAME`, `DB_PROD_PASSWORD`; test 전용 `TEST_DB_USERNAME`, `TEST_DB_PASSWORD` |
| Query 준비 | `DB_MIN_COVERAGE_RATIO`, `DB_START_TOLERANCE_INTERVALS` |
| Image/provider 선택 | `METADATA_EXTRACTOR_BACKEND=heuristic\|local_ocr\|hybrid\|openai`, `SEARCH_INTENT_RESOLVER_BACKEND=heuristic\|openai` |
| OpenAI | `OPENAI_API_KEY`, `OPENAI_METADATA_MODEL`, `OPENAI_INTENT_MODEL`, `OPENAI_REQUEST_TIMEOUT_SECONDS`, `OPENAI_METADATA_TIMEZONE` |
| 동시성과 이미지 제한 | `SEARCH_MAX_CONCURRENCY`, `SEARCH_MAX_IMAGE_BYTES`, `SEARCH_MAX_IMAGE_PIXELS`, `SEARCH_MAX_IMAGE_DIMENSION` |
| Progressive 멱등성 | 2절의 검색 전용 Redis 변수 |

JDBC 형식 URL은 `jdbc:` prefix를 제거해 정규화한다. `auto`는 database URL이 있으면 PostgreSQL을 사용하고, deployment가 아닌 환경에서 URL이 없으면 memory를 사용한다. Staging과 production은 database URL 없는 `auto`를 startup에서 거절한다.


## 계정 정책

Backend 설정은 사용 가능한 구현을 정하며 계정 권한을 대신하지 않는다. OpenAI backend가 설정되어 있어도 FREE 요청은 로컬에서만 처리한다. PAID는 설정된 공급자를 사용할 수 있고, 로컬 전용 설정도 계속 유효하다. 운영에서 외부 호출을 명시적으로 활성화하기 전까지 기존 로컬 전용 설정을 유지한다. Progressive Redis는 완료 TTL과 진행 중 TTL의 합 동안 접수 등급을 추가 보관하며 기록이 없으면 새 입력 단계가 필요하다.
