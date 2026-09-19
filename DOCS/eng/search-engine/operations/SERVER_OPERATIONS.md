# Search Engine Server Start and Stop Guide

This document explains how to start, verify, stop, and restart the FastAPI Search Engine Server from Windows PowerShell.

Environment, Redis, database, concurrency and input-limit settings are documented in [server configuration](CONFIGURATION.md).

```text
Project directory: C:\project\catchnextmoving\analyze
Server URL:       http://127.0.0.1:8000
Health endpoint:  http://127.0.0.1:8000/api/v1/health
API documentation:http://127.0.0.1:8000/docs
```

## 1. Start the server in the foreground

```powershell
Set-Location 'C:\project\catchnextmoving\analyze'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Keep this PowerShell window open while the server is running. A successful startup prints messages similar to these:

```text
Uvicorn running on http://127.0.0.1:8000
Application startup complete.
```

## 2. Stop the foreground server

Press the following keys in the PowerShell window that is running the server:

```text
Ctrl + C
```

This is the preferred graceful shutdown method.

## 3. Start the server in the background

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

The printed number is the launcher process ID. Do not use `--reload` for a long-running background test server. Restart the server explicitly after code changes.

## 4. Verify the server

Call the health endpoint:

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/v1/health' -Method Get
```

Expected output:

```text
status      : ok
service     : Catch Next Moving API
environment : local
version     : 0.1.0
```

Call readiness separately before routing traffic:

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/v1/health/readiness' -Method Get
```

Readiness checks every configured PostgreSQL and idempotency Redis dependency. It returns HTTP `200` only when all configured dependencies respond; a configured but unreachable DB or Redis returns `503` with the corresponding `database` or `redis` field set to `unreachable`.

Inspect the process listening on port 8000:

```powershell
Get-NetTCPConnection -LocalPort 8000 -State Listen |
    Select-Object LocalAddress, LocalPort, OwningProcess
```

No output means that no server is listening on port 8000.

## 5. Stop a background server

Resolve and inspect the exact process using port 8000:

```powershell
$searchServerProcessId = $null
$searchServerConnection = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue |
    Select-Object -First 1

if ($null -eq $searchServerConnection) {
    Write-Output 'The Search Engine Server is not running.'
} else {
    $searchServerProcessId = $searchServerConnection.OwningProcess
    Get-Process -Id $searchServerProcessId |
        Select-Object Id, ProcessName, Path, StartTime
}
```

After confirming that it is the Search Engine Server, stop only that process:

```powershell
if ($null -ne $searchServerProcessId) {
    Stop-Process -Id $searchServerProcessId
}
```

Verify that the port is no longer listening:

```powershell
Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
```

Do not use broad commands such as `Stop-Process -Name python` or `taskkill /IM python.exe`. They can terminate unrelated development servers and jobs.

## 6. Restart after code changes

Perform these steps in order:

1. Find the process listening on port 8000.
2. Stop only that process.
3. start the background server again.
4. Call the health endpoint.

The following PowerShell commands stop the current listener and start the server again:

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

Wait briefly for startup and verify the health endpoint:

```powershell
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/v1/health' -Method Get
```

## 7. Use automatic reload during development

Use `--reload` only in a foreground terminal while actively editing code:

```powershell
Set-Location 'C:\project\catchnextmoving\analyze'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Press `Ctrl + C` in the same terminal to stop it. Running the reload watcher as a detached background server is discouraged because watcher processes can remain after a failed reload.

## 8. Inspect logs

Read the latest standard output:

```powershell
Get-Content 'C:\project\catchnextmoving\analyze\fastapi-dev.out.log' -Tail 50
```

Read the latest error output:

```powershell
Get-Content 'C:\project\catchnextmoving\analyze\fastapi-dev.err.log' -Tail 50
```

Follow new error output continuously:

```powershell
Get-Content 'C:\project\catchnextmoving\analyze\fastapi-dev.err.log' -Tail 50 -Wait
```

## 9. Verify V2 sidecar readiness

V2 search depends on artifacts owned by the Spring/batch backend. Backend migration V40 creates empty partitioned `chart_window_price_feature_v2_{window_size}` structures and build-state rows; it does not copy historical rows or create active HNSW indexes during Flyway. The Search Engine Server reads these artifacts but never creates, backfills, indexes, or activates them.

Before Spring makes V2 selectable, run the backend sidecar workflow and confirm every required unit is `ACTIVE`. The backend operations sequence is `status`, `backfill`, `index`, `status`, and `activate`; use `deactivate` for an emergency traffic stop. A `READY` unit has validated data and an index but is not yet traffic-enabled.

For query-plan verification, use representative V2 inputs and confirm that the plan prunes `interval_code` partitions and performs price-vector candidate ordering/limiting inside the materialized `price_candidates` stage. `feature_version`, interval, market type, symbol, and time filters belong on the `price_feature` scan. The full-key fixed-feature join and catalog join must also occur inside that stage so volume and asset/instrument/product filters are applied before its limit. Ordering must remain on `price_feature.price_embedding`; the outer query should only project and deterministically order the bounded candidates.

If a V2 sidecar table or required column is missing, the request returns a failed result with `CANDIDATE_SEARCH_FAILED`. There is no automatic V1 fallback. Correct the backend artifact state or stop new V2 selection in Spring; do not add schema-changing recovery to this service.

## 10. Troubleshooting

### Port 8000 is already in use

```powershell
Get-NetTCPConnection -LocalPort 8000 -State Listen |
    Select-Object LocalAddress, LocalPort, OwningProcess
```

Inspect the process and stop it only when it is the Search Engine Server.

### The health endpoint returns 404

Incorrect URL:

```text
http://127.0.0.1:8000/health
```

Correct URL:

```text
http://127.0.0.1:8000/api/v1/health
```

### Process access is denied

If process inspection or shutdown is denied, open PowerShell as Administrator, resolve the target PID again, and then run the command.

## Engine branch boundary

Deployable engine-id validation, checkpoint preservation, and runtime registry live on `develop`. Search V2 remains local-only on `local` and `experiment/search-v2`. Sync `develop` into `local`; never merge `local` wholesale into `develop`. Promote V2 only through a new branch created from `develop` after an explicit approval decision.

[Korean counterpart](../../../ko/search-engine/operations/SERVER_OPERATIONS_ko.md)
