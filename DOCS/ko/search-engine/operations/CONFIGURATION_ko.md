# 검색서버 설정

검색서버의 환경 설정, 의존성 연결, 동시 실행과 입력 제한을 관리한다.
[서버 실행·종료](SERVER_OPERATIONS_ko.md), [모니터링 설정](../monitoring/CONFIGURATION_ko.md).

[영문 대응 문서](../../../eng/search-engine/operations/CONFIGURATION.md).

## 1. 설정 로딩과 시작 검증

설정은 애플리케이션 생성 시 한 번 읽는다. `APP_ENV`는 `local`, `test`, `development`, `staging`, `production`을 허용하며 `dev`, `stage`, `prod`는 각각 정식 이름으로 정규화하고 그 외 값은 시작 시 거절한다. staging과 production은 production DB 변수 우선순위를 사용하며 repository backend가 `auto`이면 database URL을 필수로 요구한다. 잘못된 backend 이름, API prefix, IANA timezone, 수치 범위와 활성 의존성의 필수 설정 누락도 첫 검색 요청이 아니라 서버 시작 단계에서 실패한다. 활성 `postgres` backend에는 database URL이 필요하고, 활성 `openai` backend에는 `OPENAI_API_KEY`가 필요하다. Progressive 실행에는 Redis 연결 설정이 필요하며 사용할 수 없으면 HTTP 503으로 fail-closed된다. 예외 및 디버그 출력에 값이 노출되지 않도록 접속 URL과 자격 증명은 `Settings` 표현에서 제외한다. 활성화되지 않은 provider에는 자격 증명을 요구하지 않으며, OpenAI key가 없는 `hybrid` metadata 추출은 기존 local fallback을 계속 사용한다.

프로세스 환경 변수는 값이 명시적인 빈 문자열이어도 `.env`와 profile 파일보다 우선한다. 따라서 빈 값으로 상속된 선택 설정을 비활성화할 수 있지만, 활성 backend의 필수 설정이라면 시작 단계에서 실패한다.

## 2. 검색 멱등성 Redis

Progressive `/input-pattern`, `/results`의 멱등성은 Spring Session/SSE Redis와 분리된 검색 전용 Redis를 사용한다. 로컬 개발은 개발자가 전용 Redis를 기동했을 때 `127.0.0.1:6380`을 사용한다. 중앙 운영 배포는 내부 주소 `search-redis:6379`의 `redis:8.2-alpine`을 사용하고 password와 AOF를 활성화한다. [클라이언트 수명 주기](../code/RUNTIME_ko.md).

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
블로킹 검색 작업 수다. [실행 환경 구현](../code/RUNTIME_ko.md)을 참고한다.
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

## 4. Native CPU 병렬 설정과 OCR 진단

각 프로세스는 독립 RapidOCR engine으로 구성된 가변 pool 하나를 소유한다. pool 크기 1은 기존 단일 engine 동작을 유지하며, 더 큰 값은 RapidOCR의 변경 가능한 detector/classifier/recognizer 상태를 공유하지 않고 그 수만큼 OCR 호출을 동시에 실행한다. 1 이상 `SEARCH_MAX_CONCURRENCY` 이하로 설정하며 변경 후에는 프로세스를 재시작하거나 다시 배포해야 한다.

명시적인 실험 설정이 없으면 OpenCV와 RapidOCR ONNX Runtime 세션은 라이브러리 기본값을 유지한다. 격리 비교에는 다음 설정을 사용할 수 있다.

```dotenv
OCR_ENGINE_POOL_SIZE=1
OPENCV_NUM_THREADS=
OCR_ONNX_INTRA_OP_THREADS=
OCR_ONNX_INTER_OP_THREADS=
```

각 pool slot은 최초 사용 시 자신의 detection, classification, recognition 세션을 lazy 생성한다. `OPENCV_NUM_THREADS`는 OpenCV를 통해 프로세스 전체에 적용한 뒤 값을 다시 읽어 검증한다. 두 OCR 설정은 모든 pool slot의 RapidOCR ONNX Runtime 세션에 전달한다. 명시 thread 값은 1 이상이며 프로세스에 보이는 논리 CPU 수 이하여야 한다. 빈 값이면 `cv2.setNumThreads`를 호출하지 않고 RapidOCR package의 ONNX Runtime 값도 덮어쓰지 않는다. 이 설정은 ONNX Runtime의 execution mode를 바꾸지 않는다. 특히 inter-op thread를 지정했다고 해서 기존 sequential graph 실행이 parallel로 바뀌었다고 해석하지 않는다. pool을 늘리면 model session 메모리와 native thread 수요도 함께 늘며, OpenCV와 다른 작업을 제외해도 설정된 intra-op 상한은 대략 `OCR_ENGINE_POOL_SIZE * OCR_ONNX_INTRA_OP_THREADS`로 볼 수 있다.

모니터링이 활성화되면 `search_stage_duration_seconds`에서 `ocr_engine_pool_wait`, `ocr_engine_initialization`(lazy 초기화된 slot마다 성공 1회), `ocr_inference_lock_wait`, `ocr_inference`를 구분한다. `search_ocr_engine_pool_size`는 설정 slot 수를, `search_ocr_engines_active`는 사용 중인 slot 수를 제공한다. 각 slot은 방어적인 inference lock을 유지하고 pool checkout은 서로 독립된 engine 사이의 동시 실행을 허용한다. `search_runtime_threads{runtime,component,setting}`과 정제된 `runtime thread setting observed` event는 실행 중인 OpenCV runtime과 실제 RapidOCR det/cls/rec ONNX 세션에서 다시 읽은 값을 제공한다. ONNX Runtime의 값 `0`은 자체 기본 thread 선택이 활성화됐다는 뜻이며, 한 번의 추론에서 실제 사용한 thread 수를 측정한 값은 아니다.

통제된 pool 비교에서는 같은 이미지들, 독립 사용자 수, 요청 시간, web worker topology, `SEARCH_MAX_CONCURRENCY`, DB 상태, container CPU 할당, native thread 설정을 유지한다. 측정 전 모든 slot을 warm-up하고 pool 1과 더 큰 값 하나를 run마다 비교한다. 성공 수, 구간 내 완료 처리량과 drain 수, latency 분포, 구간 전체 host/container CPU·메모리, OCR 네 단계 분포, worker queue, pool 사용률, 관측 runtime 설정을 함께 수집한 다음 native thread 설정은 별도로 조정한다. CPU 감소만으로 latency나 capacity 개선을 판단하지 말고 결과 정확도와 응답 계약도 비교한다.

## 5. PostgreSQL 연결 풀과 조회 제한

각 Python 프로세스는 FastAPI lifespan 동안 PostgreSQL connection pool 하나를 소유하고 repository와 readiness가 함께 사용한다. pool 최소 크기 기본값은 1, 최대 크기는 `SEARCH_MAX_CONCURRENCY`, 획득 timeout은 5초이며 요청 잔여 시간보다 길게 기다리지 않는다. PostgreSQL session은 읽기 전용이며 statement timeout을 적용하고, 원본 차트 candle 조회는 설정 상한에 overflow 판정용 1행을 더한 수까지만 읽는다.

pool에서 연결을 대여할 때마다 호출자에게 전달하기 전에 psycopg-pool의 `ConnectionPool.check_connection`을 실행한다. 유휴 상태에서 죽은 연결은 pool이 폐기하고 새 연결로 교체하며, 대여마다 가벼운 검증 왕복 비용이 추가된다. 검사 직후에도 연결이 끊길 수 있으므로 명시적으로 선언한 repository 읽기 작업은 실패 연결을 폐기하고 전체 읽기를 새 연결에서 최대 한 번 재시도한다. 재시도 대상은 SQLSTATE class `08`, `57P01`(`AdminShutdown`), `57P02`(`CrashShutdown`), `57P03`(`CannotConnectNow`)과 SQLSTATE가 없는 psycopg `OperationalError` 또는 `InterfaceError`다. statement timeout(`57014`), 잘못된 SQL·schema 오류, 결과 계약 오류, pool 획득 timeout과 모든 쓰기 작업은 재시도하지 않는다. 재시도에 별도 시간 예산을 주지 않으며 pool 획득·connect·statement timeout은 동일한 검색 잔여 deadline을 계속 따른다. 이 안전 정책은 고정 동작이므로 환경변수를 추가하지 않는다.

```dotenv
DATABASE_CONNECT_TIMEOUT_SECONDS=5
DATABASE_STATEMENT_TIMEOUT_SECONDS=20
DATABASE_POOL_MIN_SIZE=1
DATABASE_POOL_MAX_SIZE=4
DATABASE_POOL_ACQUIRE_TIMEOUT=5s
DATABASE_MAX_SOURCE_CANDLES=3000
```

`DATABASE_MAX_SOURCE_CANDLES`는 원본 차트 구간에서 읽는 candle 수만 제한한다. 과거 후보 수를 제어하는 설정이 아니다. 유효 과거 후보 목표값은 `top_k * 10`이며 최종 응답 수 10, 20, 30에 대해 완전한 후보 100, 200, 300개다. 불완전한 candle window를 제외하면 repository가 목표값을 채우기 위해 더 많은 feature row를 page 단위로 조회할 수 있다.

## 6. 이미지 입력 제한

```dotenv
SEARCH_MAX_IMAGE_BYTES=8388608
SEARCH_MAX_IMAGE_PIXELS=12000000
SEARCH_MAX_IMAGE_DIMENSION=4096
```

이미지 제한은 frontend 및 Spring의 공통 8 MiB 정책과 같으며 내부 검색 서버 경계에서도 다시 검증한다. `SEARCH_MAX_IMAGE_BYTES`는 환경별로 더 낮출 수 있지만 8 MiB를 초과할 수 없다. multipart 입력은 raw body 전체 복사 대신 표준 parser로 streaming하며 overhead도 1 MiB로 제한한다. OpenCV/OCR 작업 전에 PNG/JPEG magic, 명시된 MIME 일치 여부, pixel 수와 한 변 길이를 검증한다.

## 7. OpenAI 클라이언트와 실패 처리

[공유 OpenAI 클라이언트와 실패 변환](../code/RUNTIME_ko.md)을 따른다. 제공자 선택과 환경값은 아래 설정 표에서 관리한다.

## 8. 설정 기준표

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
| 동시성과 native runtime | `SEARCH_MAX_CONCURRENCY`, `OCR_ENGINE_POOL_SIZE`, 선택 `OPENCV_NUM_THREADS`, `OCR_ONNX_INTRA_OP_THREADS`, `OCR_ONNX_INTER_OP_THREADS` |
| 이미지 제한 | `SEARCH_MAX_IMAGE_BYTES`, `SEARCH_MAX_IMAGE_PIXELS`, `SEARCH_MAX_IMAGE_DIMENSION` |
| Progressive 멱등성 | 2절의 검색 전용 Redis 변수 |

JDBC 형식 URL은 `jdbc:` prefix를 제거해 정규화한다. `auto`는 database URL이 있으면 PostgreSQL을 사용하고, deployment가 아닌 환경에서 URL이 없으면 memory를 사용한다. Staging과 production은 database URL 없는 `auto`를 startup에서 거절한다.


## 계정 정책

Backend 설정은 사용 가능한 구현을 정하며 계정 권한을 대신하지 않는다. OpenAI backend가 설정되어 있어도 FREE 요청은 로컬에서만 처리한다. PAID는 설정된 공급자를 사용할 수 있고, 로컬 전용 설정도 계속 유효하다. 운영에서 외부 호출을 명시적으로 활성화하기 전까지 기존 로컬 전용 설정을 유지한다. Progressive Redis는 완료 TTL과 진행 중 TTL의 합 동안 접수 등급을 추가 보관하며 기록이 없으면 새 입력 단계가 필요하다.

## V2 후보 조회 설정

`SEARCH_RETRIEVAL_MODE=ann|exact`의 기본값은 `ann`이다. ANN에서는 transaction 범위의 `SEARCH_HNSW_EF_SEARCH=200`(40–1000), strict iterative scan, `SEARCH_HNSW_MAX_SCAN_TUPLES=20000`(1000–1000000)을 사용하며 pgvector 0.8 이상이 필요하다. `exact`는 거리 표현식에 0을 더해 vector index 정렬을 비활성화하는 비교 실험용 모드다. 엔진은 계속 registry를 통해 요청별로 선택하며 이 설정으로 V1 요청이 V2로 바뀌지 않는다. 현재 지원 구간은 12–144봉을 유지한다.

조회할 주기와 봉 수에 맞춰 `python scripts/build_window_index.py --interval 1h --size 24`를 실행하면 연속된 바이낸스 완성봉 전체의 로컬 인덱스를 만든다. 전체 지원 주기와 길이를 만들 때는 `--all`, 한 주기의 모든 길이는 `--interval 4h --all`을 사용한다. 같은 주기의 원본은 한 번 읽고, 각 길이의 파일을 같은 스냅샷에서 생성한다. `--missing-only`는 현재 형식의 완성 파일을 건너뛴다. 기존 캔들 변경까지 갱신하려면 이 옵션을 생략한다. `--through`를 명시하면 해당 마감 시각이 일치하는 파일만 건너뛴다. 빌더와 API의 `SEARCH_WINDOW_INDEX_ROOT`를 같은 위치로 설정한다. 기본 경로는 실행 디렉터리 기준 `artifacts/window-index`다. 저장소에는 이전·새 세대와 SQLite WAL을 담을 공간이 필요하다. 빌더는 일관된 PostgreSQL 스냅샷을 읽어 과거 정정과 삭제까지 다시 반영한다. 시간대가 있는 `--through` 값으로 마지막 종가 시각을 지정할 수 있다. 검색은 읽기 전용으로 완성된 한 세대를 사용한다. 빌드와 검색을 동시에 실행하면 검색 프로세스가 WAL 보조 파일에도 접근할 수 있어야 한다. 재빌드는 후보에 들 수 있는 페이지만 읽도록 범위를 기록하는 형식 3으로 저장한다. 읽기 연결은 SQLite와 운영체제가 허용하는 범위에서 파일당 최대 약 2 GiB를 메모리 매핑할 수 있다. 이전 형식도 조회할 수 있으며, 캔들 정정이나 새 형식을 반영할 때 재생성한다. 파일이 없거나 호환되지 않으면 기존 PostgreSQL 검색을 사용한다.

갱신 시에는 배치 경계를 걸치는 봉을 포함해 모든 원본 배치를 검사한다. 시각·시가·고가·저가·종가·거래대금의 SHA-256이 일치하는 구간은 기존 인덱스를 재사용한다. 봉 수는 충분해도 결측 때문에 연속 구간이 없는 배치도 해시를 기록한다. 값이 달라진 구간은 다시 계산하고, 삭제된 데이터나 상장 종목의 구간은 같은 SQLite 트랜잭션에서 제거한다. 원본 해시가 없는 파일은 처음 갱신할 때 전체를 계산한다. 모든 구간을 강제로 계산하려면 `--rebuild`를 사용한다. 신규 봉 수집이나 과거 데이터 정정 후 갱신을 실행하면 검색 파일에도 반영된다.

여러 주기와 여러 가중치로 바이낸스 전체를 검색할 때는 `python scripts/build_bar_index.py`로 `SEARCH_WINDOW_INDEX_ROOT`에 `native-bars.sqlite3`를 생성할 수 있다. 현물·USDⓈ-M 선물의 지원 주기별 완성봉을 담는다. 새 봉 수집이나 과거 정정 후 같은 명령으로 갱신한다. PostgreSQL의 일관된 스냅샷에서 원본 전체를 읽어 변경된 블록과 목록을 하나의 SQLite 트랜잭션으로 반영한다. `--root`로 저장 경로, `--through`로 시간대를 포함한 마지막 마감 시각을 지정한다. 검색 프로세스는 해당 디렉터리와 사용 중인 WAL 보조 파일을 읽을 수 있어야 한다.

[영문 문서](../../../eng/search-engine/operations/CONFIGURATION.md)
