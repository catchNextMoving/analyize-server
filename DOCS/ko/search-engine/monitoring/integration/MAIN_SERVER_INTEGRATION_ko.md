# 검색서버 모니터링 메인서버 연동

메인서버·중앙 배포 담당자에게 전달하는 계약이다. 메트릭 주소·인증 방식, 지표 이름·단위·라벨,
로그 형식·출력 위치와 수집·대시보드·알림 연결에 필요한 파일을 정의한다.
검색서버의 환경변수와 활성화 방법은 [모니터링 설정](../CONFIGURATION_ko.md)에서 관리한다.
[영문 대응 문서](../../../../eng/search-engine/monitoring/integration/MAIN_SERVER_INTEGRATION.md).

메인서버 저장소가 로컬 연결과 환경별 공용 대시보드·알림 생성을 관리한다. 운영 연결·배포 검증은 중앙 배포에서 수행한다.

검색서버를 공통 Prometheus/Grafana/Alloy/Loki에 연결한다. Spring이 모니터링 데이터를 중계하지 않는다.
PostgreSQL과 검색 Redis exporter는 기존 공통 구성을 사용한다. 별도 모니터링 스택, 외부 알림 전송,
분산 추적은 이번 구현에 포함하지 않는다. 실행 환경에 연결하는 작업은 별도 배포 단계다.

## 1. 메인서버 전달 요약

| 전달 항목 | 계약 |
|---|---|
| 서비스 식별자 | `search-engine` |
| 메트릭 경로 | 검색서버의 기존 HTTP 포트에서 `GET /metrics`. `/api/v1` 접두사 밖에 둠 |
| 로컬 호스트 주소 예시 | `http://127.0.0.1:8000/metrics` |
| 기존 Docker 수집기 주소 예시 | `http://host.docker.internal:8000/metrics`. 바인딩·방화벽 접근 확인 필요 |
| 운영 수집 대상 | 중앙 배포에서 정하는 독립 검색 인스턴스의 내부 주소·포트. 문서에 확정 운영 주소를 가정하지 않음 |
| 인증 방식 | HTTP Basic. 사용자 이름은 `MONITORING_USERNAME`이며 기본값 `prometheus`. 비밀번호는 `MONITORING_PASSWORD` |
| 성공·거절 응답 | Prometheus 텍스트 형식 / 인증 누락·오류 401 / 기능 비활성 404 |
| 로컬 수집 예시 | 15초 주기, 5초 타임아웃, job 이름 `search-engine` |
| 수집기가 붙이는 메트릭 라벨 | `service=search-engine`, 로컬 `environment=local`·운영 `prod`, 독립 `instance`, 선택적 `deployment_slot` |
| 로그 출력 | 표준 출력(stdout)에 JSON Lines. 선택적으로 `MONITORING_LOG_FILE=logs/search-engine.json` |
| 로컬 파일 위치 예시 | 저장소 루트에서 실행 시 `C:/project/catchnextmoving/analyze/logs/search-engine.json`. 기본 설정에서는 파일을 생성하지 않음 |
| Alloy 내부 파일 경로 예시 | 기존 수집기 안에 `/var/log/search-engine/search-engine.json`으로 마운트 |
| 파일 회전 | 활성 파일 10 MiB, 백업 3개. 제공한 파일 수집 예시는 활성 파일명을 사용 |
| Grafana 파일 | [monitoring/grafana/search-engine.json](../../../../../monitoring/grafana/search-engine.json). 계측 확인용 참고 대시보드. 공용 배포 원본과 UID 계약은 4절 참고 |
| 로컬 수집·로그 예시 | [scrape.example.yml](../../../../../monitoring/local/prometheus/scrape.example.yml), [search-engine.example.alloy](../../../../../monitoring/local/alloy/search-engine.example.alloy) |
| 계측 확인용 알림 예시 | [alerts.yml](../../../../../monitoring/prometheus/alerts.yml), [alerts.test.yml](../../../../../monitoring/prometheus/alerts.test.yml) |

메인서버·중앙 배포는 자기 영역의 수집기, 마운트, 대상 탐색과 인증정보 주입을 구성한다. 검색서버는
앱 계측 계약과 참고 파일을 관리하며 공용 대시보드·알림의 배포 원본은 메인서버가 관리한다. 분산 추적은 다음 단계이며 외부 알림 전달은 중앙 배포 소유다.
이 문서의 작성만으로 메인서버의 작업 중인 파일이나 실행 구성을 변경하지 않는다.

수집 대상마다 독립된 웹서버 프로세스를 지정한다. 여러 프로세스·복제본을 번갈아 응답시키는 주소는
현재 집계 방식에 맞지 않는다. 배포 제약은 [모니터링 설정](../CONFIGURATION_ko.md)의 2절을 따른다.
인증정보는 메트릭 엔드포인트에만 사용하며 내부망과 운영 TLS 경계로 전송을 보호한다.

## 2. 로그 형식과 수집 계약

진단 이벤트는 UTF-8 JSON Lines로 표준 출력과 선택적 파일에 기록한다. 정상 이벤트는 INFO,
기술적·도메인 실패는 ERROR다. 이 스트림은 HTTP 시도, 실제 검색, 처리 단계, 멱등성 이벤트를 다루며
기존 Uvicorn·애플리케이션 로그 형식과는 독립적이다.

Alloy 호환 필드는 `@timestamp`(UTC ISO 8601), `level`, `service=search-engine`, `environment`, `message`다.
기본 환경명은 `local`, `test`, `dev`, `staging`, `prod`이며 `MONITORING_ENVIRONMENT`로 재정의할 수 있다.
`instance`는 `MONITORING_INSTANCE` → `HOSTNAME` → `unknown`, `deployment_slot`은 `DEPLOYMENT_SLOT` → `unknown`이다.
중앙 배포는 이 값을 Prometheus target 및 Loki 스트림 라벨과 일치시킨다.
선택 필드는 `request_id`, `flow`, `stage`, `failure_stage`, `failure_reason`, `outcome`, `elapsed_ms`, `error_type`, `retry_attempt`, `operation`, `warning_codes`,
`method`, `route`, `status`, `response_bytes`다. 요청 ID는 `[A-Za-z0-9_.:-]{1,128}`에 맞을 때만 기록한다.
이는 로그 제한이며 기존 요청 계약을 바꾸지 않는다. 원본 URL·쿼리 문자열, 프롬프트, 이미지, 파일명,
SQL·바인드 값, 헤더, 인증정보, 예외 메시지, 스택 지역변수는 이 이벤트에 포함하지 않는다.
요청·사용자 ID는 Prometheus 또는 Loki 인덱스 라벨로 사용하지 않는다.

### JSON 로그 예시

아래는 가상의 한 줄 검색 실행 이벤트다. 선택 필드는 이벤트마다 다르며 request_id는 조회용 JSON
필드이고 인덱스 라벨이 아니다. 단계·검색 이벤트는 스레드로 전달된 요청 문맥을 사용하고 HTTP 완료
이벤트는 파싱된 요청에서 ID를 얻는다. 파싱 실패에는 요청 ID가 없을 수 있다.

```json
{"@timestamp":"2026-09-05T01:00:00+00:00","level":"INFO","service":"search-engine","environment":"local","instance":"host.docker.internal:8000","deployment_slot":"single","message":"search operation completed","request_id":"req-example","flow":"results","outcome":"ok","elapsed_ms":125.4,"warning_codes":[]}
```

Alloy는 service/environment/instance 및 필요한 deployment_slot 스트림 라벨을 붙이고 level을 추출한다. 제공한 대시보드 필터를
사용하려면 instance를 Prometheus와 일치시킨다. 로그의 elapsed_ms는 **밀리초**, 시간 메트릭은 **초**다.
현재 진단 스트림에는 분산 추적 trace_id/span_id를 아직 추가하지 않았다.

## 3. 메트릭 계약

`service`, `environment`, `instance`, 선택적인 `deployment_slot`은 수집 설정에서 붙인다.
앱 라벨은 종류가 제한된 메서드·등록 경로·상태·흐름·단계·코드만 사용한다. 미등록 경로는
`__unmatched__`, 알 수 없는 메서드는 `OTHER`로 합친다. 생존·준비 상태와 메트릭 경로는 HTTP 집계에서
제외한다. 현재 FastAPI 버전의 유효 경로 문맥을 사용해 라우터 접두사를 보존하고 원본 경로는 라벨로 쓰지 않는다.

| 메트릭 이름 | 타입 | 단위 | 앱이 붙이는 라벨 | 집계 의미 |
|---|---|---|---|---|
| `search_http_requests_total` | Counter | 건 | `method`, `route`, `status` | 재시도·캐시 응답·검증 실패를 포함한 HTTP 시도. 전송 미완료 상태의 취소는 관측상 499로 기록하며 응답 계약은 바꾸지 않는다. |
| `search_http_request_duration_seconds` | Histogram | 초 | `method`, `route` | 요청 파싱·워커 대기·응답 전송을 포함한 HTTP 시간. |
| `search_http_response_size_bytes` | Histogram | 바이트 | `route` | 전송 완료한 본문 바이트. 프록시 압축 이전이며 헤더·중단된 전송은 제외. |
| `search_http_requests_in_progress` | Gauge | 개 | 없음 | 현재 프로세스가 처리 중인 HTTP 시도. |
| `search_operations_total` | Counter | 건 | `flow`, `status` | 실제 integrated/input-pattern/results 서비스 실행. 완료 캐시 재사용과 실행 전 거절은 제외하며 도메인 상태와 예외인 error/cancelled를 구분. |
| `search_operation_duration_seconds` | Histogram | 초 | `flow`, `status` | 워커 대기·Redis 조정을 제외한 실제 검색 시간. 검색은 성공했어도 Redis 완료 저장 실패로 HTTP 503이 될 수 있음. |
| `search_stage_duration_seconds` | Histogram | 초 | `flow`, `stage`, `outcome` | 메타데이터·의도·입력 준비·특징 조립·이미지 형상·OCR engine pool 대기·engine 초기화·inference lock 대기·OCR 추론·후보 검색·기준 캔들 조회·재정렬·OpenAI·Redis·PostgreSQL 실행 시간. ok는 해당 경계 밖으로 예외가 나오지 않았다는 뜻이며 처리된 실패는 검색 상태·경고로 확인. |
| `search_idempotency_events_total` | Counter | 건 | `stage`, `outcome` | acquired, completed(완료 응답 재사용), in_progress, key_reused, store_unavailable, completion_lost. 한 시도에서 실행권 획득과 후속 실패가 함께 기록될 수 있음. |
| `search_progressive_errors_total` | Counter | 건 | `code` | 실행 전 키 검증·특징/문맥 버전·옵션 충돌을 포함한 점진적 검색 HTTP 오류 코드. 미래의 미등록 코드는 OTHER로 합침. |
| `search_postgres_connection_events_total` | Counter | 건 | `outcome`, `error_type`, `retry_attempt`, `operation` | 명시적 읽기 경계의 연결 사건. `retrying`, `succeeded_after_retry`, 최종 `failed`를 구분한다. attempt는 `0` 또는 `1`, operation은 고정된 repository 작업 이름이다. 요청 ID는 연계 JSON 이벤트에만 두며 Prometheus 라벨로 만들지 않는다. |
| `search_warnings_total` | Counter | 건 | `flow`, `code` | 실제 응답마다 중복을 제거한 경고 코드별 건수. |
| `search_candidates_count` | Histogram | 개 | 없음 | 재정렬 전 후보 목록 크기. 빈 결과는 0, 후보 조회 예외는 제외. |
| `search_results_count` | Histogram | 개 | `flow` | 실제 ok/not_found 결과 검색의 반환 목록 크기. 점진적 검색의 중첩 result_set도 집계. |
| `search_workers_active` | Gauge | count | 없음 | 현재 실행 중인 블로킹 검색 작업 수. Redis 조정을 포함하며 호출자가 취소해도 실제 작업 종료까지 집계한다. |
| `search_worker_limit` | Gauge | count | 없음 | 프로세스별 검색 동시 실행 상한인 `SEARCH_MAX_CONCURRENCY`. 기본값 4이며 Uvicorn 프로세스 수가 아니다. |
| `search_ocr_engine_pool_size` | Gauge | count | 없음 | 프로세스별 독립 RapidOCR slot 설정 수인 `OCR_ENGINE_POOL_SIZE`. 기본값 1. |
| `search_ocr_engines_active` | Gauge | count | 없음 | 현재 사용 중인 RapidOCR slot 수. pool 크기와 `ocr_engine_pool_wait` 지연을 함께 비교한다. |
| `search_worker_queue_duration_seconds` | Histogram | 초 | 없음 | 실제 워커에 진입한 호출의 대기 시간. 대기 중 취소는 제외. |
| `search_runtime_threads` | Gauge | thread 수 또는 runtime sentinel | `runtime`, `component`, `setting` | 활성 OpenCV runtime과 RapidOCR det/cls/rec ONNX 세션에서 다시 읽은 값. ONNX Runtime `0`은 runtime 기본 선택이며 실행 thread가 0개라는 뜻이 아님. |

처리 시간은 초 단위 히스토그램이며 120초까지 버킷을 둔다. 응답 크기·후보·결과 개수도 히스토그램이다.
p95/p99는 버킷으로 계산하며 인스턴스별 백분위 값을 평균내거나 중첩 단계 시간을 합산하지 않는다.
OpenAI 시간은 SDK 내부 재시도를 포함한 호출 전체 시간이며 전송 시도별 건수가 아니다. PostgreSQL 실행
시간은 statement deadline 설정과 쿼리 실행을 포함하며 풀 대기·행 소비를 별도 측정하지 않는다.
연결 사건 counter는 단계 시간과 분리된다. 첫 실행 실패 후 재시도 성공은 실패·성공 단계 표본과 `retrying`·`succeeded_after_retry` 연결 사건을 함께 만든다.
Redis eval은 명령을, 기존 exporter는 Redis 서버 상태를 측정한다. 검색 흐름 밖 단계는 flow=other다.
이미지·모델·데이터 버전 값을 메트릭 라벨에 추가하지 않는다.

Python 플랫폼·GC 수집기를 포함한다. Linux /proc 기반 CPU·RSS 지표는 Windows에서 없을 수 있으며
호스트·컨테이너 자원 한도와 다르다. 이벤트 루프 지연, 별도 DB 풀 포화, 토큰·비용, 특징 데이터 최신성·
준비 상태, 운영 유사 데이터의 응답 크기·성능 측정, 지속 프로파일링은 후속 범위다.

### 실제 노출되는 히스토그램 이름과 라벨 값

히스토그램은 `<이름>_bucket{le="..."}`, `<이름>_sum`, `<이름>_count`를 노출하며 버킷에 `le` 라벨이
추가된다. 예를 들어 `search_stage_duration_seconds_count`는 측정한 단계 횟수이고 `_sum`은 누적 초다.
개수 분포는 `search_candidates_count_bucket`, `search_candidates_count_sum`,
**`search_candidates_count_count`**로 노출한다. `search_results_count_*`도 같은 규칙이다.
`_count_count`는 후보·결과 개수가 아니라 목록을 몇 번 측정했는지를 뜻한다.
클라이언트가 추가하는 `_created`는 Unix 초 단위 생성 시각이며 사건 발생 건수가 아니다.

| 라벨 | 값·소유 범위 |
|---|---|
| `method` | GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS, TRACE, CONNECT. 그 밖은 OTHER |
| `route` | 등록된 전체 경로 템플릿. 미등록 경로는 `__unmatched__` |
| 검색 `flow` | `integrated`, `input-pattern`, `results`. 그 문맥 밖의 단계 시간은 `other` |
| HTTP `status` | 문자열 HTTP 상태 코드. 전송 미완료 취소는 관측상 499 |
| 검색 `status` | `ok`, `needs_clarification`, `invalid_request`, `not_found`, `failed`, `error`, `cancelled`. 예상하지 못한 반환 타입은 `unknown` |
| 시간 측정 `stage` | `metadata_extraction`, `intent_resolution`, `query_preparation`, `feature_assembly`, `image_shape`, `candidate_search`, `query_candle_load`, `reranking`, `openai_request`, `redis_eval`, `postgres_execute` |
| 단계 `outcome` | `ok`, `error`, `cancelled` |
| 멱등성 `stage` | `input-pattern`, `results`. 그 밖은 `other` |
| 멱등성 `outcome` | `acquired`, `completed`, `in_progress`, `key_reused`, `store_unavailable`, `completion_lost` |
| 점진적 검색 오류 `code` | `IDEMPOTENCY_KEY_REQUIRED`, `INVALID_IDEMPOTENCY_KEY`, `REQUEST_IN_PROGRESS`, `IDEMPOTENCY_KEY_REUSED`, `IDEMPOTENCY_STORE_UNAVAILABLE`, `FEATURE_VERSION_MISMATCH`, `CONTEXT_SCHEMA_VERSION_MISMATCH`, `SEARCH_OPTIONS_MISMATCH`, `OTHER` |
| PostgreSQL 연결 `outcome` | `retrying`, `succeeded_after_retry`, `failed` |
| PostgreSQL `retry_attempt` | `0`, `1` |
| PostgreSQL `operation` | `market_symbol_find_by_symbol`, `market_symbol_find_by_base_asset`, `market_data_get_candles`, `candidate_search` |
| 검색 경고 `code` | 기존 [WarningCode 계약](../../../../../app/shared/enums.py)의 값. 자유 형식 경고 메시지를 넣지 않음 |

유한 처리 시간 버킷은 `0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 30, 60, 120`초다.
응답 바이트 버킷은 `1024, 8192, 65536, 262144, 1048576, 4194304, 16777216`이다.
후보 개수 버킷은 `0, 1, 5, 10, 25, 50, 100, 250, 500, 1000`, 결과는 `0, 1, 5, 10, 25, 50, 100`이다.
모든 히스토그램은 `+Inf`도 포함한다. 라벨이 있는 시계열은 첫 사건 발생 전 없을 수 있으므로 부재를
무조건 0건이나 수집 장애로 해석하지 않는다. `up`은 검색 `/metrics`가 아닌 Prometheus가 만드는 지표다.

추가 클라이언트 수집기는 `python_info`(값 1의 Gauge, implementation/version 관련 라벨),
`python_gc_objects_collected_total`, `python_gc_objects_uncollectable_total`, `python_gc_collections_total`
(Counter, generation 라벨)을 포함한다. Linux 프로세스 지표는 `process_cpu_seconds_total`(CPU 초),
`process_resident_memory_bytes`, `process_virtual_memory_bytes`, `process_start_time_seconds`(Unix 시작 시각),
`process_open_fds`, `process_max_fds`(파일 디스크립터 개수)를 노출할 수 있다. 플랫폼에 따른 부재를 0으로 표시하지 않는다.


## 4. 공용 원본 소유권과 운영 수용 기준

| 소유 영역 | 담당 |
|---|---|
| 검색서버 | `/metrics` 인증·지표 이름/단위/앱 라벨, JSON 로그 형식, 환경·실행 단위 설정 |
| 메인서버 저장소 | 공용 대시보드·알림 원본, 환경별 생성기, 로컬 수집 연결 |
| 중앙 배포 저장소 | 검증된 원본 SHA 고정, 실제 대상·secret·네트워크, 운영 stdout 수집, 보관·용량·알림 전달 |

메인서버의 `DOCS/ko/deploy/PRODUCTION_MONITORING_ko.md`와 `SEARCH_MONITORING_ko.md`를 함께 따른다.
공용 원본은 메인서버의 `monitoring/grafana/dashboards/search-engine.json`과
`monitoring/prometheus/alerts.yml`이며 `monitoring/render.py`로 생성한다.
검색서버의 `monitoring/grafana/search-engine.json`과 규칙 예시는 계측 확인용이다.
공용 대시보드·알림을 이 참고 파일로 덮어쓰거나 별도 운영 생성기를 만들지 않는다.

공용 대시보드 UID는 `<DASHBOARD_PREFIX>-search-engine`이다. 로컬은 `weasel-local-search-engine`,
운영 접두사는 중앙에서 지정한다. 공용 Grafana의 데이터 소스 UID는 `prometheus`, `loki`이며 URL·인증은
중앙에서 주입한다. `ENVIRONMENT`는 쿼리·알림의 환경 범위를 고정하여 All을 선택해도 다른 환경을 합치지 않는다.
`ALERT_PREFIX`는 환경별 알림 이름을 구분한다. 실제 수집 대상의 environment도 같은 값이어야 한다.

1. 로컬 연결은 메인서버의 `monitoring/local/Connect-SearchMonitoring.ps1`과 시작·검증 절차를 따른다.
   검색서버의 `monitoring/local/` 예시는 Windows 호스트 파일 수집 설명용이며 운영에 그대로 복사하지 않는다.
2. 운영 검색 이미지에 [모니터링 설정](../CONFIGURATION_ko.md)의 운영 설정 조각과 의존성·secret을 주입한다.
   독립 프로세스별 주소, instance와 배포 슬롯을 지정한다. 로드밸런서 뒤의 단일 주소로 합쳐 수집하지 않는다.
3. Prometheus target에 service/environment/instance/deployment_slot을 붙인다. `external_labels`만으로
   로컬 저장 쿼리의 라벨이 생기지는 않는다. 지표의 환경·인스턴스·슬롯은 수집기가 소유한다.
4. 운영 Alloy는 컨테이너 stdout의 외부 봉투를 벗긴 뒤 Python JSON을 파싱한다. `@timestamp`와
   service/environment/instance/deployment_slot/level을 보존하고, request_id는 조회 필드로만 둔다.
   원본 URL·요청 ID·사용자 ID를 인덱스 라벨로 추가하지 않는다.
5. 인증 수집, 실제 HTTP·검색·단계 표본과 연결된 JSON 로그를 확인한다. blue/green 각각을 선택했을 때
   다른 슬롯이나 환경이 섞이지 않고, 한 슬롯의 실패가 다른 슬롯의 정상 요청으로 희석되지 않아야 한다.
   표본 없는 성공 쿼리는 문법 검증일 뿐이다. 실패·복구 시험은 격리된 대상으로 수행한다.
6. 중앙 배포에서 보관 기간·저장공간·컨테이너 로그 회전·알림 수신처와 배포 시 target 등록·제거를 확인한다.
   로컬 3일 보관과 Windows 경로를 운영 정책으로 가정하지 않는다.

시작 규칙은 수집 실패 2분 지속, 최근 5분 최소 20건 조건에서 HTTP 또는 실제 검색 실패율 5% 초과가
5분 지속될 때 알린다. needs_clarification/invalid_request/not_found는 기술적 실패가 아니다.
실제 운영 규칙은 메인서버의 환경별 원본으로 생성하고 임계값은 중앙에서 확정한다.
target 등록 자체의 누락, 외부 가용성, DB/Redis 준비 상태는 이 규칙만으로 보장하지 않는다.
분산 추적과 외부 알림 전송은 별도 후속 범위다.

검색서버 참고 규칙의 회귀 검증은 저장소 루트에서 실행한다.

```powershell
docker run --rm --network none --read-only --tmpfs /tmp --mount "type=bind,source=$($PWD.Path)/monitoring/prometheus,target=/rules,readonly" --workdir /rules --entrypoint /bin/promtool prom/prometheus:v3.14.0 test rules alerts.test.yml
```

[영문 문서](../../../../eng/search-engine/monitoring/integration/MAIN_SERVER_INTEGRATION.md)
