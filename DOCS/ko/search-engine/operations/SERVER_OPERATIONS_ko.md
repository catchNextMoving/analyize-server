# 검색엔진 서버 실행 및 종료 가이드

이 문서는 Windows PowerShell에서 Search Engine Server(FastAPI)를 켜고, 확인하고, 종료하는 방법을 설명한다.

실행에 필요한 환경변수·Redis·DB·동시성·입력 제한은 [검색서버 설정](CONFIGURATION_ko.md)에서 관리한다.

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
version     : 0.1.0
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

## 9. V2 sidecar 준비 상태 확인하기

V2 검색은 Spring/batch backend가 소유하는 artifact에 의존한다. Backend V40 migration은 partitioned `chart_window_price_feature_v2_{window_size}` 빈 구조와 build 상태 row를 만들지만, Flyway 실행 중에 과거 row를 복사하거나 HNSW index를 활성화하지 않는다. 검색엔진 서버는 이 artifact를 읽기만 하며 생성, backfill, index 생성, 활성화를 수행하지 않는다.

Spring에서 V2를 선택 가능하게 만들기 전에 backend sidecar 작업의 `status`, `backfill`, `index`, `status`, `activate` 순서를 수행하고 필요한 모든 unit이 `ACTIVE`인지 확인한다. 비상 시 신규 V2 traffic을 막을 때는 `deactivate`를 사용한다. `READY`는 data와 index validation은 끝났지만 아직 traffic이 활성화되지 않은 상태다.

Query plan을 확인할 때는 대표 V2 입력으로 `interval_code` partition pruning이 일어나고, 가격 vector 후보 정렬과 limit가 materialized `price_candidates` 단계 안에서 수행되는지 확인한다. `feature_version`, interval, market type, symbol, 시간 조건은 `price_feature` scan에 있어야 한다. 전체 key fixed feature 조인과 catalog 조인도 같은 단계 안에서 수행해 거래량과 asset/instrument/product 조건을 limit 전에 적용해야 한다. 정렬은 `price_feature.price_embedding`을 유지해야 하며, 바깥 쿼리는 제한된 후보의 투영과 결정론적 정렬만 수행해야 한다.

V2 sidecar table이나 필수 column이 없으면 요청은 `CANDIDATE_SEARCH_FAILED`를 포함한 실패 결과를 반환한다. V1 자동 fallback은 없다. Backend artifact 상태를 복구하거나 Spring에서 신규 V2 선택을 중지해야 하며, 이 서비스에 schema 변경 복구 로직을 추가하지 않는다.

## 10. 자주 발생하는 문제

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

## 검색엔진 브랜치 경계

배포 가능한 엔진 ID 검증, 체크포인트 보존, runtime registry는 `develop`에 둔다. 검색 V2는 `local`과 `experiment/search-v2`에서만 관리한다. `develop`을 `local`로 동기화하되 `local` 전체를 `develop`로 병합하지 않는다. V2는 명시적 승격 결정 뒤 `develop`에서 새로 만든 브랜치로만 옮긴다.

[영문 문서](../../../eng/search-engine/operations/SERVER_OPERATIONS.md)
