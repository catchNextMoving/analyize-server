# 검색서버 모니터링 설정

검색서버에서 메트릭과 JSON 로그를 활성화하는 담당자를 위한 설정 문서다.
수집 주소·인증 계약, 지표 이름·단위·라벨, 로그 형식과 메인서버 연결 절차는
[메인서버 연동 문서](integration/MAIN_SERVER_INTEGRATION_ko.md)에서 관리한다.
[영문 대응 문서](../../../eng/search-engine/monitoring/CONFIGURATION.md).

## 1. 설정값과 활성화

| 환경변수 | 기본값 | 설정 의미 |
|---|---|---|
| `MONITORING_ENABLED` | `false` | 인증이 필요한 `GET /metrics` 활성화 |
| `MONITORING_USERNAME` | `prometheus` | 메트릭 수집용 HTTP Basic 사용자 이름 |
| `MONITORING_PASSWORD` | 미설정 | 메트릭 활성화 시 필수. 비밀번호는 secret 또는 Git에서 제외된 로컬 환경 파일로 주입 |
| `MONITORING_JSON_LOGS` | `false` | 진단 이벤트를 JSON Lines로 표준 출력에 기록 |
| `MONITORING_LOG_FILE` | 미설정 | JSON 로그의 추가 파일 출력 경로. JSON 로그 활성화 필요 |
| `MONITORING_ENVIRONMENT` | `APP_ENV`에서 변환 | 로그 환경명. 기본 production→prod, development→dev. 수집기·대시보드의 환경명과 일치시킴 |
| `MONITORING_INSTANCE` | `HOSTNAME`, 없으면 `unknown` | 로그의 실행 단위 이름. Prometheus target의 `instance`와 일치시킴 |
| `DEPLOYMENT_SLOT` | `unknown` | 로그의 배포 슬롯. 예: `blue`, `green`, 로컬 `single` |


메트릭과 JSON 로그는 독립적으로 활성화할 수 있다. 환경변수 로딩·우선순위는
[검색서버 설정](../operations/CONFIGURATION_ko.md)을 따른다.

메트릭과 로그를 함께 켜는 예시다. 비밀번호 자리표시는 실제 비밀번호로 교체하며 저장소에 커밋하지 않는다.

```dotenv
MONITORING_ENABLED=true
MONITORING_USERNAME=prometheus
MONITORING_PASSWORD=<별도로-생성한-비밀번호>
MONITORING_JSON_LOGS=true
# 선택: 표준 출력 외에 파일에도 기록
# MONITORING_LOG_FILE=logs/search-engine.json
```

모니터링은 기본 비활성이다. 무시되는 로컬 환경 파일이나 배포 secret에 `MONITORING_ENABLED=true`,
`MONITORING_USERNAME=prometheus`, 별도로 생성한 `MONITORING_PASSWORD`를 설정한다. 인증정보 누락·공백은
시작 시 오류다. `GET /metrics`는 HTTP Basic 인증이 필요하며 OpenAPI에 표시하지 않는다. 비활성 상태는
404, 잘못되거나 누락된 인증정보는 401이다. 인증정보는 이 엔드포인트에만 사용한다. 내부 네트워크에서
수집하고 운영 전송 구간에는 네트워크·프록시 경계의 TLS 보호를 적용한다.

## 2. 프로세스 구성 제약

이번 모니터링 구현은 **독립 수집 대상 하나당 Uvicorn 웹서버 프로세스 하나**를 지원하며, 그 안의 검색 스레드는 동시에 실행된다. 저장소의 Docker 명령에는 워커 수 재정의가 없다. `--workers N`을 2 이상으로 추가하지 않는다. 모니터링은 1이 아닌 `WEB_CONCURRENCY`와
`PROMETHEUS_MULTIPROC_DIR`를 거부하지만 CLI 워커 인수는 배포 검토가 필요하다. 복제본·블루그린 슬롯마다
별도 수집 대상과 `instance`/`deployment_slot` 라벨을 둔다. 복제본이 번갈아 응답하는 로드밸런서 주소를
수집 대상으로 사용하지 않는다. Python 멀티프로세스 메트릭 합산과 여러 워커의 회전 로그 파일 공유는
아직 지원하지 않는다. 카운터는 프로세스 재시작 시 초기화되며 업무·정산용 영구 집계가 아니다.

웹서버 프로세스 하나에서도 검색은 기본 최대 4개까지 동시에 실행된다. 프로세스 수와 검색 동시 실행 수의 차이는
[검색서버 설정](../operations/CONFIGURATION_ko.md)의 3절에서 설명한다.

## 3. JSON 로그 출력 설정

`MONITORING_JSON_LOGS=true`는 표준 출력에 구조화 진단 이벤트를 남긴다.
`MONITORING_LOG_FILE=logs/search-engine.json`을 추가하면 UTF-8 로컬 파일에도 기록하고 10 MiB마다 회전하여
백업 세 개를 유지한다. 로그 경로를 설정하려면 JSON 로그를 활성화해야 한다. 상대 경로는 서버 작업
디렉터리 기준이며 생성된 `logs/`는 Git에서 제외된다. 앱 수명주기에 파일을 열고 닫으며 출력 실패가
검색 결과를 바꾸지 않는다. 정상 이벤트는 INFO, 기술적·도메인 실패는 ERROR다. 기존 Uvicorn·애플리케이션
로그 설정은 독립적이며 새 스트림은 HTTP 시도, 실제 검색, 처리 단계, 멱등성 이벤트를 다룬다.

## 4. 검색서버 자체 확인

1. 위 설정을 주입하고 [서버 실행·종료 가이드](../operations/SERVER_OPERATIONS_ko.md)에 따라 재시작한다. 설정은 앱 생성 시 읽는다.
2. 아래 명령에서 수집 비밀번호를 입력하고 HTTP 200과 Prometheus 텍스트 응답을 확인한다. 사용자 이름을 바꿨다면 명령도 맞춘다.
3. 인증 없는 요청은 401, 모니터링을 끄고 재시작한 상태에서는 404인지 확인한다.
4. 테스트 검색을 실행하여 표준 출력에서 JSON 이벤트를 확인한다. 파일 출력을 설정했다면 서버 작업 디렉터리 기준 파일에도 기록되는지 확인한다.
5. 실제 수집기 연결과 대시보드·알림 확인은 [메인서버 연동 문서](integration/MAIN_SERVER_INTEGRATION_ko.md)의 수용 기준을 따른다.

```powershell
curl.exe --fail --user prometheus http://127.0.0.1:8000/metrics
```


## 5. 로컬·운영 설정 경계

동일 앱 코드를 사용하고 환경변수만 다르게 주입한다. 아래 파일은 모니터링 설정 조각이며 이 경로에서
자동 로딩되지 않는다. 로컬은 기존 `.env.local`에 병합하고 운영은 중앙 배포 환경변수로 주입한다.
DB·Redis·provider 설정과 수집 비밀번호는 별도로 필요하다.

| 구분 | 로컬 | 운영 |
|---|---|---|
| 설정 예시 | [local/search.env.example](../../../../monitoring/local/search.env.example) | [production/search.env.example](../../../../monitoring/production/search.env.example) |
| 앱 환경 | `APP_ENV=local` | `APP_ENV=production` |
| 모니터링 환경 | `local` | `prod` 또는 중앙에서 정한 환경명 |
| 로그 | stdout + 선택적 로컬 파일 | stdout, `MONITORING_LOG_FILE=`로 상속된 파일 경로 해제 |
| 실행 단위 | 예: `host.docker.internal:8000` | 예: `search-engine-blue`. 실제 값은 인스턴스마다 지정 |
| 슬롯 | `single` | 실제 `blue`/`green` 등 |
| 수집 예시 | `monitoring/local/` 아래 Windows/Docker 예시 | 내부 대상·secret·컨테이너 stdout 수집을 중앙에서 구성 |

`MONITORING_ENVIRONMENT`는 로그 식별자이며 `APP_ENV`의 DB 선택이나 앱 동작을 바꾸지 않는다.
추가 식별자는 공백을 제외하고 1~128자의 영문·숫자·`_ . : -`만 허용한다. 미설정 시 기존 환경명 변환을
유지하고, 인스턴스·슬롯의 `unknown`은 운영에서 중앙 배포가 실제 값으로 교체한다.
`MONITORING_INSTANCE`를 비우면 `HOSTNAME`을 사용한다. 세 식별자를 앱 메트릭 라벨로 추가하지 않으며
Prometheus/Loki의 최종 라벨을 중앙 배포에서 같은 값으로 맞춘다.

한 웹서버 프로세스당 독립 수집 대상이라는 제약은 운영에도 적용한다. 원본 파일의 10MiB·백업 3개는
시간 기준 보관 정책이 아니다. 로컬 3일 수집 이력 보관값이나 Windows 로그 경로를 운영에 복사하지 않는다.
운영 보관 기간·용량·컨테이너 로그 회전은 중앙 배포에서 결정한다.

[영문 문서](../../../eng/search-engine/monitoring/CONFIGURATION.md)
