# Search Engine Server Start and Stop Guide

This document explains how to start, verify, stop, and restart the FastAPI Search Engine Server from Windows PowerShell.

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
```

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

## 9. Troubleshooting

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

## 10. Search Idempotency Redis Configuration

Progressive `/input-pattern` and `/results` idempotency uses a dedicated Redis process, separate from Spring Session/SSE Redis. Local Docker Compose publishes it at `127.0.0.1:6380` with 4 GB, `noeviction`, and AOF enabled.
Each Python process creates one Redis client and connection pool during the FastAPI lifespan, reuses that pool for all idempotency Lua operations, and closes it during application shutdown. Do not create and close a new Redis client for each claim, completion, or release command.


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

Requests carrying an Idempotency-Key fail closed with HTTP 503 when Redis is unconfigured or a connection/write/`noeviction` error occurs. Keep both rollout flags `false` until the Spring DTO and header integration is ready. Enable the V2 response first and required-header mode last.