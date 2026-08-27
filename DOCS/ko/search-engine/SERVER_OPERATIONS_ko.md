# 검색엔진 서버 실행 및 종료 가이드

이 문서는 Windows PowerShell에서 Search Engine Server(FastAPI)를 켜고, 확인하고, 종료하는 방법을 설명한다.

프로젝트 경로와 기본 주소는 다음과 같다.

```text
프로젝트 경로: C:\project\catchnextmoving\analyze
서버 주소:     http://127.0.0.1:8000
상태 확인:     http://127.0.0.1:8000/api/v1/health
API 명세:      http://127.0.0.1:8000/docs
```

## 1. 가장 간단하게 서버 켜기

PowerShell을 열고 다음 명령어를 입력한다.

```powershell
Set-Location 'C:\project\catchnextmoving\analyze'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

정상적으로 실행되면 터미널에 다음과 비슷한 메시지가 표시된다.

```text
Uvicorn running on http://127.0.0.1:8000
Application startup complete.
```

이 방식은 서버가 실행되는 동안 해당 PowerShell 창을 계속 열어 둬야 한다.

## 2. 서버 끄기

서버를 실행한 PowerShell 창에서 다음 키를 누른다.

```text
Ctrl + C
```

이 방법이 가장 안전하고 간단한 정상 종료 방법이다.

## 3. 백그라운드에서 서버 켜기

PowerShell 창을 닫아도 테스트 서버를 계속 실행하려면 다음 명령어를 사용한다.

```powershell
Set-Location 'C:\project\catchnextmoving\analyze'

$searchServerProcess = Start-Process `
    -FilePath 'C:\project\catchnextmoving\analyze\.venv\Scripts\python.exe' `
    -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8000' `
    -WorkingDirectory 'C:\project\catchnextmoving\analyze' `
    -RedirectStandardOutput 'C:\project\catchnextmoving\analyze\fastapi-dev.out.log' `
    -RedirectStandardError 'C:\project\catchnextmoving\analyze\fastapi-dev.err.log' `
    -WindowStyle Hidden `
    -PassThru

$searchServerProcess.Id
```

출력된 숫자는 시작 프로세스 ID다. 백그라운드 실행에서는 `--reload`를 사용하지 않는다. 변경된 코드를 적용하려면 아래 재시작 절차를 따른다.

## 4. 서버가 실행 중인지 확인하기

상태 확인 API를 호출한다.

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/v1/health' -Method Get
```

정상 응답 예시는 다음과 같다.

```text
status      : ok
service     : Catch Next Moving API
environment : local
version     : 0.1.0-beta.1
```

트래픽을 연결하기 전 readiness를 별도로 확인한다.

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/v1/health/readiness' -Method Get
```

readiness는 설정된 PostgreSQL과 idempotency Redis 의존성을 모두 실제 확인한다. 설정된 모든 의존성이 응답할 때만 HTTP `200`이며, 설정된 DB 또는 Redis가 응답하지 않으면 해당 `database` 또는 `redis` 값이 `unreachable`인 `503`을 반환한다.

8000번 포트를 사용하는 프로세스를 확인하려면 다음 명령어를 사용한다.

```powershell
Get-NetTCPConnection -LocalPort 8000 -State Listen |
    Select-Object LocalAddress, LocalPort, OwningProcess
```

아무 결과도 나오지 않으면 8000번 포트에서 서버가 실행되고 있지 않은 것이다.

## 5. 백그라운드 서버 끄기

먼저 8000번 포트를 실제로 점유한 프로세스를 확인한다.

```powershell
$searchServerProcessId = $null
$searchServerConnection = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue |
    Select-Object -First 1

if ($null -eq $searchServerConnection) {
    Write-Output '검색서버가 실행 중이지 않습니다.'
} else {
    $searchServerProcessId = $searchServerConnection.OwningProcess
    Get-Process -Id $searchServerProcessId |
        Select-Object Id, ProcessName, Path, StartTime
}
```

표시된 프로세스가 검색서버가 맞는지 확인한 뒤 해당 프로세스만 종료한다.

```powershell
if ($null -ne $searchServerProcessId) {
    Stop-Process -Id $searchServerProcessId
}
```

종료 여부를 확인한다.

```powershell
Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
```

`Stop-Process -Name python`이나 `taskkill /IM python.exe`처럼 모든 Python 프로세스를 한꺼번에 종료하는 명령은 사용하지 않는다. 다른 개발 서버나 작업까지 함께 종료될 수 있다.

## 6. 변경된 코드로 서버 재시작하기

다음 순서로 진행한다.

1. 8000번 포트의 검색서버 프로세스를 확인한다.
2. 해당 프로세스만 종료한다.
3. 백그라운드 실행 명령으로 서버를 다시 켠다.
4. 상태 확인 API를 호출한다.

한 PowerShell 창에서 실행할 때는 다음 명령을 사용할 수 있다.

```powershell
$searchServerConnection = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue |
    Select-Object -First 1

if ($null -ne $searchServerConnection) {
    Stop-Process -Id $searchServerConnection.OwningProcess
}

Set-Location 'C:\project\catchnextmoving\analyze'

Start-Process `
    -FilePath 'C:\project\catchnextmoving\analyze\.venv\Scripts\python.exe' `
    -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8000' `
    -WorkingDirectory 'C:\project\catchnextmoving\analyze' `
    -RedirectStandardOutput 'C:\project\catchnextmoving\analyze\fastapi-dev.out.log' `
    -RedirectStandardError 'C:\project\catchnextmoving\analyze\fastapi-dev.err.log' `
    -WindowStyle Hidden
```

서버가 시작될 시간을 잠깐 기다린 후 확인한다.

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/v1/health' -Method Get
```

## 7. 개발 중 자동 재시작 사용하기

코드를 수정할 때마다 자동으로 다시 불러오게 하려면 포그라운드 터미널에서만 `--reload`를 사용한다.

```powershell
Set-Location 'C:\project\catchnextmoving\analyze'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

종료할 때는 같은 터미널에서 `Ctrl + C`를 누른다. 자동 재시작 프로세스를 백그라운드로 실행하면 감시 프로세스가 남을 수 있으므로 장시간 테스트 서버에는 권장하지 않는다.

## 8. 로그 확인하기

백그라운드 서버의 최근 일반 로그를 확인한다.

```powershell
Get-Content 'C:\project\catchnextmoving\analyze\fastapi-dev.out.log' -Tail 50
```

최근 오류 로그를 확인한다.

```powershell
Get-Content 'C:\project\catchnextmoving\analyze\fastapi-dev.err.log' -Tail 50
```

새 로그를 실시간으로 계속 확인하려면 `-Wait`를 추가한다.

```powershell
Get-Content 'C:\project\catchnextmoving\analyze\fastapi-dev.err.log' -Tail 50 -Wait
```

## 9. 자주 발생하는 문제

### 8000번 포트가 이미 사용 중인 경우

```powershell
Get-NetTCPConnection -LocalPort 8000 -State Listen |
    Select-Object LocalAddress, LocalPort, OwningProcess
```

프로세스를 확인한 뒤 검색서버가 맞을 때만 해당 PID를 종료한다.

### 상태 확인 주소에서 404가 나오는 경우

잘못된 주소:

```text
http://127.0.0.1:8000/health
```

올바른 주소:

```text
http://127.0.0.1:8000/api/v1/health
```

### 명령 실행 권한이 거부되는 경우

일반 PowerShell에서 프로세스 조회나 종료가 거부되면 PowerShell을 관리자 권한으로 실행한 뒤, 종료 대상 PID를 다시 확인하고 명령을 실행한다.

## 10. 검색 멱등성 Redis 설정

Progressive `/input-pattern`, `/results`의 멱등성은 Spring Session/SSE Redis와 분리된 검색 전용 Redis를 사용한다. 로컬 개발은 개발자가 전용 Redis를 기동했을 때 `127.0.0.1:6380`을 사용한다. 중앙 운영 배포는 내부 주소 `search-redis:6379`의 `redis:8.2-alpine`을 사용하고 password와 AOF를 활성화한다. 자세한 계약은 `CENTRAL_DEPLOYMENT_ko.md`를 따른다.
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
SEARCH_IDEMPOTENCY_REQUIRED=false
PROGRESSIVE_RESPONSE_V2_ENABLED=false
```

Redis가 설정되지 않았거나 연결·쓰기 오류가 발생하면 Idempotency-Key가 있는 요청은 HTTP 503으로 fail-closed된다. Spring DTO와 header 연동이 완료되기 전에는 두 rollout flag를 `false`로 유지하고, V2 응답을 먼저 활성화한 뒤 header 필수 모드를 활성화한다.

## 11. 시작 시점 설정 검증과 검색 시간 예산

설정은 애플리케이션 생성 시 한 번 읽는다. `APP_ENV`는 `local`, `test`, `development`, `staging`, `production`을 허용하며 `dev`, `stage`, `prod`는 각각 정식 이름으로 정규화하고 그 외 값은 시작 시 거절한다. staging과 production은 production DB 변수 우선순위를 사용하며 repository backend가 `auto`이면 database URL을 필수로 요구한다. 잘못된 backend 이름, API prefix, IANA timezone, 수치 범위와 활성 의존성의 필수 설정 누락도 첫 검색 요청이 아니라 서버 시작 단계에서 실패한다. 활성 `postgres` backend에는 database URL이 필요하고, 멱등성 필수 모드에는 Redis host가 필요하며, 활성 `openai` backend에는 `OPENAI_API_KEY`가 필요하다. 예외 및 디버그 출력에 값이 노출되지 않도록 접속 URL과 자격 증명은 `Settings` 표현에서 제외한다. 활성화되지 않은 provider에는 자격 증명을 요구하지 않으며, OpenAI key가 없는 `hybrid` metadata 추출은 기존 local fallback을 계속 사용한다.

프로세스 환경 변수는 값이 명시적인 빈 문자열이어도 `.env`와 profile 파일보다 우선한다. 따라서 빈 값으로 상속된 선택 설정을 비활성화할 수 있지만, 활성 backend의 필수 설정이라면 시작 단계에서 실패한다. 테스트나 런타임 준비 코드가 의도적으로 환경 입력을 바꿀 때는 `clear_settings_cache()`로 설정 캐시를 초기화한다.

검색 작업의 운영 시간 예산은 60초다. `OPENAI_REQUEST_TIMEOUT_SECONDS`는 1초 이상 59초 이하, `SEARCH_IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS`는 60초 이상이어야 하고, retry-after 값은 in-progress TTL보다 작아야 한다. 동기 검색 worker는 실제 작업을 중단하지 못하는 인위적인 비동기 wrapper timeout으로 강제 취소하지 않는다. worker가 시간 예산 안에 실제로 종료될 수 있도록 provider와 repository 작업에는 제한된 I/O timeout을 사용해야 한다.
요청 deadline은 worker가 동시성 slot을 기다리기 전에 시작하므로 queue 대기시간도 60초 예산에 포함한다. 각 OpenAI 호출과 PostgreSQL 작업은 남은 예산을 기준으로 timeout을 계산한다. 각 Python 프로세스는 FastAPI lifespan 동안 PostgreSQL connection pool 하나를 소유하고 repository와 readiness가 함께 사용한다. pool 최소 크기 기본값은 1, 최대 크기는 `SEARCH_MAX_CONCURRENCY`, 획득 timeout은 5초이며 요청 잔여 시간보다 길게 기다리지 않는다. PostgreSQL session은 읽기 전용이며 statement timeout을 적용하고, 원본 차트 candle 조회는 설정 상한에 overflow 판정용 1행을 더한 수까지만 읽는다.

```dotenv
DATABASE_CONNECT_TIMEOUT_SECONDS=5
DATABASE_STATEMENT_TIMEOUT_SECONDS=20
DATABASE_POOL_MIN_SIZE=1
DATABASE_POOL_MAX_SIZE=4
DATABASE_POOL_ACQUIRE_TIMEOUT=5s
DATABASE_MAX_SOURCE_CANDLES=3000
SEARCH_MAX_IMAGE_BYTES=8388608
SEARCH_MAX_IMAGE_PIXELS=12000000
SEARCH_MAX_IMAGE_DIMENSION=4096
```

이미지 제한은 frontend 및 Spring의 공통 8 MiB 정책과 같으며 내부 검색 서버 경계에서도 다시 검증한다. `SEARCH_MAX_IMAGE_BYTES`는 환경별로 더 낮출 수 있지만 8 MiB를 초과할 수 없다. multipart 입력은 raw body 전체 복사 대신 표준 parser로 streaming하며 overhead도 1 MiB로 제한한다. OpenCV/OCR 작업 전에 PNG/JPEG magic, 명시된 MIME 일치 여부, pixel 수와 한 변 길이를 검증한다.

`DATABASE_MAX_SOURCE_CANDLES`는 원본 차트 구간에서 읽는 candle 수만 제한한다. 과거 후보 수를 제어하는 설정이 아니다. 유효 과거 후보 목표값은 `top_k * 10`이며 최종 응답 수 10, 20, 30에 대해 완전한 후보 100, 200, 300개다. 불완전한 candle window를 제외하면 repository가 목표값을 채우기 위해 더 많은 feature row를 page 단위로 조회할 수 있다.

OpenAI provider가 활성화되면 애플리케이션 lifespan 동안 SDK client 하나를 생성해 metadata와 intent 호출이 같은 HTTP connection pool을 공유하고 종료 시 닫는다. 예상 가능한 provider timeout, API 실패, 잘못된 구조화 응답은 구분된 오류로 변환한 뒤 문서화된 local fallback을 사용한다. 예상하지 못한 programming error는 숨기지 않는다. 안전한 실패 로그에는 `request_id`, 단계, 경과 시간, 오류 종류만 포함하고 자격 증명, 원본 prompt, image data는 기록하지 않는다.
## 12. 설정 기준표

설정 우선순위는 process environment, `.env.{APP_ENV}`, `.env`, code default 순이다. 명시적으로 빈 process 변수도 file 값을 덮어쓰며 선택 설정을 비활성화한다.

| 영역 | 변수와 현재 선택값 |
| --- | --- |
| Service | `APP_ENV`, `APP_NAME`, `API_PREFIX` |
| Repository | `SEARCH_REPOSITORY_BACKEND=auto|memory|postgres` |
| Database URL | local/test: `SEARCH_DATABASE_URL`, `DATABASE_URL`, `DB_LOCAL_URL`, `TEST_DB_URL`; staging/production: `SEARCH_DATABASE_URL`, `DATABASE_URL`, `DB_PROD_URL` |
| Database credential | `SEARCH_DATABASE_USERNAME`, `SEARCH_DATABASE_PASSWORD`, `DATABASE_USERNAME`, `DATABASE_PASSWORD`, `DB_LOCAL_USERNAME`, `DB_LOCAL_PASSWORD`, `DB_PROD_USERNAME`, `DB_PROD_PASSWORD`; test 전용 `TEST_DB_USERNAME`, `TEST_DB_PASSWORD` |
| Query 준비 | `DB_MIN_COVERAGE_RATIO`, `DB_START_TOLERANCE_INTERVALS` |
| Image/provider 선택 | `METADATA_EXTRACTOR_BACKEND=local_ocr|hybrid|openai`, `SEARCH_INTENT_RESOLVER_BACKEND=heuristic|openai` |
| OpenAI | `OPENAI_API_KEY`, `OPENAI_METADATA_MODEL`, `OPENAI_INTENT_MODEL`, `OPENAI_REQUEST_TIMEOUT_SECONDS`, `OPENAI_METADATA_TIMEZONE` |
| 동시성과 이미지 제한 | `SEARCH_MAX_CONCURRENCY`, `SEARCH_MAX_IMAGE_BYTES`, `SEARCH_MAX_IMAGE_PIXELS`, `SEARCH_MAX_IMAGE_DIMENSION` |
| Progressive rollout | `PROGRESSIVE_RESPONSE_V2_ENABLED`, `SEARCH_IDEMPOTENCY_REQUIRED` 및 10절의 검색 전용 Redis 변수 |

JDBC 형식 URL은 `jdbc:` prefix를 제거해 정규화한다. `auto`는 database URL이 있으면 PostgreSQL을 사용하고, deployment가 아닌 환경에서 URL이 없으면 memory를 사용한다. Staging과 production은 database URL 없는 `auto`를 startup에서 거절한다.
