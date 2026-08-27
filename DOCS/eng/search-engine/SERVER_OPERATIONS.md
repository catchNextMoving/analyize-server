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
version     : 0.1.0-beta.1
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

Progressive `/input-pattern` and `/results` idempotency uses a dedicated Redis process, separate from Spring Session/SSE Redis. Local development uses `127.0.0.1:6380` when a developer starts a dedicated Redis. Central production deployment uses `redis:8.2-alpine` at the internal address `search-redis:6379`, requires a password, and enables AOF; see `CENTRAL_DEPLOYMENT.md`.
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

Requests carrying an Idempotency-Key fail closed with HTTP 503 when Redis is unconfigured or a connection/write error occurs. Keep both rollout flags `false` until the Spring DTO and header integration is ready. Enable the V2 response first and required-header mode last.

## 11. Startup validation and the search time budget

Configuration is loaded once when the application is created. `APP_ENV` accepts `local`, `test`, `development`, `staging`, and `production`; aliases `dev`, `stage`, and `prod` normalize to their canonical names, while any other value fails startup. Staging and production use production database-variable precedence and require a database URL when the repository backend is `auto`. Invalid backend names, API prefixes, IANA timezones, numeric ranges, and missing requirements for an active dependency likewise fail startup instead of failing on the first search request. The active `postgres` backend requires a database URL, required idempotency requires a Redis host, and an active `openai` backend requires `OPENAI_API_KEY`. Credentials and connection URLs are excluded from the `Settings` representation so exception and debug output do not disclose them. Providers that are not active are not required to have credentials; `hybrid` metadata extraction without an OpenAI key continues to use its local fallback.

Process environment variables take precedence over `.env` and profile files even when their value is explicitly empty. An empty value can therefore disable an optional inherited setting; startup still fails when that setting is required by an active backend. Configuration caches must be reset through `clear_settings_cache()` in tests or runtime setup code that intentionally changes environment inputs.

A search operation has a 60-second operational budget. `OPENAI_REQUEST_TIMEOUT_SECONDS` must be from 1 through 59 seconds, `SEARCH_IDEMPOTENCY_IN_PROGRESS_TTL_SECONDS` must be at least 60 seconds, and the retry-after value must remain below the in-progress TTL. The synchronous search worker is not force-cancelled by an artificial asynchronous wrapper timeout; provider and repository operations must use bounded I/O timeouts so the worker can actually stop within the budget.
The request deadline starts before the worker waits for a concurrency slot, so queue time is included in the 60-second budget. Each OpenAI call and PostgreSQL operation derives its timeout from the remaining budget. Each Python process owns one PostgreSQL connection pool for its FastAPI lifespan and shares it across repositories and readiness. The minimum pool size defaults to 1, the maximum defaults to `SEARCH_MAX_CONCURRENCY`, and acquisition defaults to 5 seconds, capped by the remaining request budget. PostgreSQL sessions are read-only and apply a statement timeout; one source-chart candle query loads at most the configured number plus one overflow-detection row.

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

The image limits mirror the shared frontend and Spring 8 MiB policy and remain enforced at this internal service boundary. `SEARCH_MAX_IMAGE_BYTES` may be lowered per environment but cannot exceed 8 MiB. Multipart input is streamed through the standard parser with 1 MiB bounded overhead rather than copied as one raw body. PNG/JPEG magic, explicit MIME agreement, pixel count, and side length are validated before OpenCV/OCR work begins.

`DATABASE_MAX_SOURCE_CANDLES` limits only candles loaded for the source chart interval. It does not control historical candidate count. The valid historical-candidate target is `top_k * 10`, which means 100, 200, or 300 complete candidates for final result limits 10, 20, or 30. The repository may page through more feature rows when incomplete candle windows are excluded.

When an OpenAI provider is active, the application creates one SDK client during its lifespan, shares its HTTP connection pool across metadata and intent calls, and closes it on shutdown. Expected provider timeouts, API failures, and invalid structured responses are converted to typed failures and use the documented local fallback. Unexpected programming errors are not swallowed. Safe failure logs include `request_id`, stage, elapsed time, and error type, but never credentials, raw prompts, or image data.
## 12. Configuration reference

Configuration precedence is process environment, then `.env.{APP_ENV}`, then `.env`, then code defaults. An explicitly empty process variable overrides file values and disables an optional setting.

| Area | Variables and current choices |
| --- | --- |
| Service | `APP_ENV`, `APP_NAME`, `API_PREFIX` |
| Repository | `SEARCH_REPOSITORY_BACKEND=auto|memory|postgres` |
| Database URL | local/test: `SEARCH_DATABASE_URL`, `DATABASE_URL`, `DB_LOCAL_URL`, `TEST_DB_URL`; staging/production: `SEARCH_DATABASE_URL`, `DATABASE_URL`, `DB_PROD_URL` |
| Database credentials | `SEARCH_DATABASE_USERNAME`, `SEARCH_DATABASE_PASSWORD`, `DATABASE_USERNAME`, `DATABASE_PASSWORD`, `DB_LOCAL_USERNAME`, `DB_LOCAL_PASSWORD`, `DB_PROD_USERNAME`, `DB_PROD_PASSWORD`; test-only `TEST_DB_USERNAME`, `TEST_DB_PASSWORD` |
| Query preparation | `DB_MIN_COVERAGE_RATIO`, `DB_START_TOLERANCE_INTERVALS` |
| Image/provider selection | `METADATA_EXTRACTOR_BACKEND=local_ocr|hybrid|openai`, `SEARCH_INTENT_RESOLVER_BACKEND=heuristic|openai` |
| OpenAI | `OPENAI_API_KEY`, `OPENAI_METADATA_MODEL`, `OPENAI_INTENT_MODEL`, `OPENAI_REQUEST_TIMEOUT_SECONDS`, `OPENAI_METADATA_TIMEZONE` |
| Concurrency and image limits | `SEARCH_MAX_CONCURRENCY`, `SEARCH_MAX_IMAGE_BYTES`, `SEARCH_MAX_IMAGE_PIXELS`, `SEARCH_MAX_IMAGE_DIMENSION` |
| Progressive rollout | `PROGRESSIVE_RESPONSE_V2_ENABLED`, `SEARCH_IDEMPOTENCY_REQUIRED` plus the dedicated Redis variables in section 10 |

JDBC-style URLs are accepted and normalized by removing the `jdbc:` prefix. `auto` uses PostgreSQL when a database URL resolves and otherwise uses memory only in non-deployment environments. Staging and production reject `auto` without a database URL at startup.
