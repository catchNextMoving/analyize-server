# Search Server Monitoring Configuration

This document is for the owner enabling search-server metrics and JSON logs.
The [main-server integration contract](integration/MAIN_SERVER_INTEGRATION.md) owns the collection address/authentication,
metric names/units/labels, log schema and shared-stack integration procedure.
[Korean counterpart](../../../ko/search-engine/monitoring/CONFIGURATION_ko.md).

## 1. Settings and activation

| Environment variable | Default | Meaning |
|---|---|---|
| `MONITORING_ENABLED` | `false` | Enable authenticated `GET /metrics` |
| `MONITORING_USERNAME` | `prometheus` | HTTP Basic username for metric collection |
| `MONITORING_PASSWORD` | Unset | Required when metrics are enabled; inject through secrets or an ignored local environment file |
| `MONITORING_JSON_LOGS` | `false` | Emit diagnostic events as JSON Lines on stdout |
| `MONITORING_LOG_FILE` | Unset | Additional JSON log file path; requires JSON logging |
| `MONITORING_ENVIRONMENT` | Derived from `APP_ENV` | Log environment; defaults map production→prod and development→dev. Match collector/dashboard environment |
| `MONITORING_INSTANCE` | `HOSTNAME`, otherwise `unknown` | Log execution identity; match the Prometheus target's `instance` |
| `DEPLOYMENT_SLOT` | `unknown` | Log deployment slot, e.g. `blue`/`green`, or `single` locally |


Metrics and JSON logs can be enabled independently. Environment loading and precedence follow
[server configuration](../operations/CONFIGURATION.md).

Example enabling both metrics and logs. Replace the password placeholder with a separately generated secret and do not commit it.

```dotenv
MONITORING_ENABLED=true
MONITORING_USERNAME=prometheus
MONITORING_PASSWORD=<separately-generated-password>
MONITORING_JSON_LOGS=true
# Optional: write to a file in addition to stdout
# MONITORING_LOG_FILE=logs/search-engine.json
```

Monitoring is opt-in. Set `MONITORING_ENABLED=true`, `MONITORING_USERNAME=prometheus` and a separately generated
`MONITORING_PASSWORD` through an ignored local environment file or deployment secrets. Missing/blank credentials
prevent startup. `GET /metrics` requires HTTP Basic authentication and is omitted from OpenAPI; disabled monitoring
returns 404. Invalid/missing credentials return 401. Credentials authorize only this endpoint. Keep it on the internal
network and protect production transport with TLS at the network/proxy boundary.

## 2. Process topology requirements

This monitoring implementation supports **one Uvicorn web-server process per independently scraped target**, with concurrent search threads inside that process. The repository Docker command has no explicit worker-count override. Do not add `--workers N` with N greater than one. Monitoring rejects `WEB_CONCURRENCY` other than 1 and
`PROMETHEUS_MULTIPROC_DIR`; CLI worker flags still need deployment review. Each replica or blue/green slot needs its
own target and `instance`/`deployment_slot` labels. Do not scrape a load-balanced address that alternates replicas.
Python Prometheus multiprocess aggregation and shared rotating log files across workers are not supported yet.
Counters reset on process restart and are operational estimates, not durable business/accounting records.

One web process still runs up to four concurrent searches by default. See section 3 of
[server configuration](../operations/CONFIGURATION.md) for the distinction between processes and search concurrency.

## 3. JSON log output configuration

Set `MONITORING_JSON_LOGS=true` for structured diagnostic events on stdout. Optional
`MONITORING_LOG_FILE=logs/search-engine.json` adds a UTF-8 local file, rotating at 10 MiB with three backups.
A log path requires JSON logging. Paths are relative to the server working directory; generated `logs/` is ignored.
The file is opened during app lifespan, closed on shutdown, and output failures do not change a search result.
Normal events use INFO; technical/domain failures use ERROR. Existing Uvicorn/application log configuration remains
independent: this stream covers HTTP attempts, actual operations, stages and idempotency events.

## 4. Search-server verification

1. Inject the settings and restart using the [start and stop guide](../operations/SERVER_OPERATIONS.md). Settings are read when the app is created.
2. Run the following command, enter the scrape password, and confirm HTTP 200 with Prometheus text output. Adjust the username if changed.
3. Confirm 401 without credentials, and 404 after disabling monitoring and restarting.
4. Run a test search and inspect JSON events on stdout. If file output is configured, confirm events in the file resolved from the server working directory.
5. Follow the [main-server integration document](integration/MAIN_SERVER_INTEGRATION.md) for actual collection and dashboard/alert acceptance.

```powershell
curl.exe --fail --user prometheus http://127.0.0.1:8000/metrics
```


## 5. Local and production configuration boundary

Use the same application code with different injected environment settings. These files are monitoring fragments,
not automatically loaded profiles. Merge the local fragment into the existing `.env.local`; inject production
settings through central deployment. Database/Redis/provider settings and the scrape secret are still required.

| Area | Local | Production |
|---|---|---|
| Example | [local/search.env.example](../../../../monitoring/local/search.env.example) | [production/search.env.example](../../../../monitoring/production/search.env.example) |
| App environment | `APP_ENV=local` | `APP_ENV=production` |
| Monitoring environment | `local` | `prod` or the centrally selected environment |
| Logs | stdout plus optional local file | stdout; `MONITORING_LOG_FILE=` clears an inherited file path |
| Execution identity | e.g. `host.docker.internal:8000` | e.g. `search-engine-blue`; set the actual identity per instance |
| Slot | `single` | actual `blue`/`green` or equivalent |
| Collection | Windows/Docker examples under `monitoring/local/` | Central internal targets, secrets and container stdout collection |

`MONITORING_ENVIRONMENT` changes log identity, not `APP_ENV` database selection or application behavior.
Identifiers accept 1-128 letters, digits and `_ . : -`, without spaces. Unset environment preserves the existing
environment mapping; central deployment replaces `unknown` instance/slot defaults with real values.
An empty `MONITORING_INSTANCE` falls back to `HOSTNAME`. These identifiers are not added to application metric labels.
Central deployment aligns the final Prometheus and Loki labels.

One web process per independent scrape target also applies in production. The source file's 10MiB/three-backup
rotation is not age-based retention. Do not copy local three-day collection retention or Windows paths into production.
Central deployment owns production retention, storage budgets and container log rotation.

[Korean counterpart](../../../ko/search-engine/monitoring/CONFIGURATION_ko.md)
