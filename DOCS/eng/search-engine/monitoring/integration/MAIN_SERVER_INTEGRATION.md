# Search Server Monitoring: Main-Server Integration

This is the handoff contract for the main-backend and central-deployment owner. It defines the metrics address,
authentication, metric names/units/labels, log schema/output locations and collection/dashboard/alert assets.
Search-server environment settings and activation belong in [monitoring configuration](../CONFIGURATION.md).
[Korean counterpart](../../../../ko/search-engine/monitoring/integration/MAIN_SERVER_INTEGRATION_ko.md).

The main-server repository owns local hookup and environment-specific shared dashboard/rule generation. Central deployment owns production hookup and deployment verification.

The search server integrates with the shared Prometheus/Grafana/Alloy/Loki stack. Spring does not proxy telemetry.
PostgreSQL and search Redis exporters remain shared. This implementation does not install another monitoring stack,
enable external notifications, or add distributed tracing. Runtime integration is a separate deployment step.

## 1. Main-server handoff summary

| Item | Contract |
|---|---|
| Service | `search-engine` |
| Metrics route | `GET /metrics` on the search server's existing HTTP port; separate from `/api/v1` |
| Local host example | `http://127.0.0.1:8000/metrics` |
| Existing Docker collector example | `http://host.docker.internal:8000/metrics`; bind/firewall reachability must be verified |
| Production target | The independently addressable internal search instance and port chosen by central deployment; no production address is fixed here |
| Authentication | HTTP Basic; `MONITORING_USERNAME` defaults to `prometheus`, `MONITORING_PASSWORD` supplies the shared scrape secret |
| Success / rejection | Prometheus text exposition / 401 for absent or invalid credentials / 404 when disabled |
| Suggested local scrape | Every 15 seconds, timeout 5 seconds, job `search-engine` |
| Metrics labels from collector | `service=search-engine`, `environment=local` locally or `prod` in production, independent `instance`; optional `deployment_slot` |
| Log output | JSON Lines on stdout; optional `MONITORING_LOG_FILE=logs/search-engine.json` |
| Local file example | `C:/project/catchnextmoving/analyze/logs/search-engine.json` when started at the repository root; no file is created by default |
| Alloy file mount example | `/var/log/search-engine/search-engine.json` inside the existing collector |
| Rotation | 10 MiB active file, three backups; use the active filename in the supplied file-source example |
| Grafana asset | [monitoring/grafana/search-engine.json](../../../../../monitoring/grafana/search-engine.json); instrumentation reference dashboard; shared deployment sources and UIDs are defined in section 4 |
| Local scrape / log examples | [scrape.example.yml](../../../../../monitoring/local/prometheus/scrape.example.yml), [search-engine.example.alloy](../../../../../monitoring/local/alloy/search-engine.example.alloy) |
| Instrumentation rule examples | [alerts.yml](../../../../../monitoring/prometheus/alerts.yml), [alerts.test.yml](../../../../../monitoring/prometheus/alerts.test.yml) |

The receiving project configures its collectors, mounts, target discovery and deployment secrets. Search owns the
application telemetry contract and reference assets; the main server owns the deployed shared dashboard/rule sources. Cross-service tracing is the next phase; external alert
transport remains owned by central deployment. Existing main-backend work is not implicitly modified by this document.

Each scrape target identifies an independent web-server process. An address alternating multiple processes/replicas
does not match the current aggregation model; see section 2 of [monitoring configuration](../CONFIGURATION.md).
Credentials are scoped to the metrics endpoint; use the internal network and production TLS boundary for transport.

## 2. Log schema and collection contract

Diagnostic events use UTF-8 JSON Lines on stdout and an optional file. Normal events use INFO; technical/domain
failures use ERROR. This stream covers HTTP attempts, actual operations, stages and idempotency events, independently
of existing Uvicorn/application log formats.

JSON fields match Alloy: `@timestamp` (UTC ISO 8601), `level`, `service=search-engine`, `environment`, `message`.
Default environments are `local`, `test`, `dev`, `staging` and `prod`; `MONITORING_ENVIRONMENT` can override them.
`instance` resolves from `MONITORING_INSTANCE` → `HOSTNAME` → `unknown`; `deployment_slot` from `DEPLOYMENT_SLOT` → `unknown`.
Central deployment matches these values to Prometheus target and Loki stream labels.
Optional fields include `request_id`, `flow`, `stage`, `failure_stage`, `failure_reason`, `outcome`, `elapsed_ms`, `error_type`, `retry_attempt`, `operation`, `warning_codes`,
`method`, `route`, `status`, `response_bytes`. Request IDs are included only when they match
`[A-Za-z0-9_.:-]{1,128}`; this logging restriction does not change the request contract.
Raw URLs/query strings, prompts, images, filenames, SQL/bind values, headers, credentials, exception messages and
stack locals are not included in these events. No request/user ID becomes a Prometheus or Loki index label.

### JSON log example

The following is a synthetic single-line operation event. Optional fields vary by event; `request_id` is a
queryable JSON field, never an index label. Stage and operation events carry the request context through worker threads.
HTTP completion events obtain it from the parsed request. Parse failures may have no request ID.

```json
{"@timestamp":"2026-09-05T01:00:00+00:00","level":"INFO","service":"search-engine","environment":"local","instance":"host.docker.internal:8000","deployment_slot":"single","message":"search operation completed","request_id":"req-example","flow":"results","outcome":"ok","elapsed_ms":125.4,"warning_codes":[]}
```

Alloy sets `service`, `environment`, `instance` and, where applicable, `deployment_slot` stream labels and extracts `level`. Keep `instance` identical to
Prometheus for the supplied dashboard's filter. Elapsed log values are **milliseconds**; duration metrics are **seconds**.
The existing diagnostic stream does not add distributed `trace_id`/`span_id` fields yet.

## 3. Metric contract

Metric labels `service`, `environment`, `instance` and optional `deployment_slot` come from the scrape configuration.
Application labels use bounded method/registered-route/status/flow/stage/code values. Unknown routes collapse to
`__unmatched__`; unknown methods to `OTHER`. Liveness, readiness and metrics paths are excluded from HTTP traffic.
The FastAPI version's effective route contexts preserve included-router prefixes without raw-path labels.

| Metric family | Type | Unit | Application labels | Meaning |
|---|---|---|---|---|
| `search_http_requests_total` | Counter | count | `method`, `route`, `status` | HTTP attempts including retries, cached responses and validation failures. An unfinished cancelled request uses synthetic 499 for telemetry only. |
| `search_http_request_duration_seconds` | Histogram | seconds | `method`, `route` | HTTP duration including parsing, worker queue and response transmission. |
| `search_http_response_size_bytes` | Histogram | bytes | `route` | Completed response body bytes before proxy compression, excluding headers/aborted bodies. |
| `search_http_requests_in_progress` | Gauge | count | none | Active HTTP attempts in this process. |
| `search_operations_total` | Counter | count | `flow`, `status` | Actual integrated/input-pattern/results service executions; completed-cache reuse and pre-execution rejections are excluded. Returned domain states are distinct from `error`/`cancelled` exceptions. |
| `search_operation_duration_seconds` | Histogram | seconds | `flow`, `status` | Actual operation time excluding worker queue and Redis coordination. An operation may succeed before Redis completion fails and HTTP returns 503. |
| `search_stage_duration_seconds` | Histogram | seconds | `flow`, `stage`, `outcome` | Metadata, intent, query preparation, feature assembly, image shape, OCR engine-pool wait, engine initialization, inference-lock wait, OCR inference, candidate search, query candle load, reranking, OpenAI, Redis and PostgreSQL execution. `ok` means no exception escaped that boundary; inspect operation status/warnings for handled failures. |
| `search_idempotency_events_total` | Counter | count | `stage`, `outcome` | `acquired`, `completed` (cached response reuse), `in_progress`, `key_reused`, `store_unavailable`, `completion_lost`. A claim decision and a later failure can both occur in one attempt. |
| `search_progressive_errors_total` | Counter | count | `code` | Progressive HTTP error codes, including key validation and feature/context/options conflicts before execution. Unknown future codes collapse to `OTHER`. |
| `search_postgres_connection_events_total` | Counter | count | `outcome`, `error_type`, `retry_attempt`, `operation` | Explicit read-boundary connection events: `retrying`, `succeeded_after_retry`, or final `failed`. Attempt is `0` or `1`; operation is one of the fixed repository operation names. Request ID remains in the correlated JSON event and is deliberately not a Prometheus label. |
| `search_warnings_total` | Counter | count | `flow`, `code` | Each distinct domain warning once per actual response. |
| `search_candidates_count` | Histogram | count | none | Candidate list size before reranking; empty is zero, raised candidate failures are excluded. |
| `search_results_count` | Histogram | count | `flow` | Returned list size for actual `ok`/`not_found` result-producing operations, including nested progressive result sets. |
| `search_workers_active` | Gauge | count | none | Currently executing blocking search calls, including Redis coordination; counted until actual worker exit after caller cancellation. |
| `search_worker_limit` | Gauge | count | none | Per-process concurrent-search limit, `SEARCH_MAX_CONCURRENCY`; default 4, not the Uvicorn process count. |
| `search_ocr_engine_pool_size` | Gauge | count | none | Configured independent RapidOCR slots per process, `OCR_ENGINE_POOL_SIZE`; default 1. |
| `search_ocr_engines_active` | Gauge | count | none | RapidOCR slots currently checked out; compare with pool size and `ocr_engine_pool_wait` latency. |
| `search_worker_queue_duration_seconds` | Histogram | seconds | none | Queue time for calls that actually start a worker; requests cancelled while waiting are excluded. |
| `search_runtime_threads` | Gauge | threads or runtime sentinel | `runtime`, `component`, `setting` | Values read back from the active OpenCV runtime and RapidOCR det/cls/rec ONNX sessions. ONNX Runtime `0` means runtime-default selection, not zero execution threads. |

Durations use seconds with buckets through 120 seconds; response size/count metrics are histograms as well. Use
histogram buckets for p95/p99; do not average instance percentiles or sum overlapping stage durations. OpenAI
measurements include SDK internal retries rather than counting each SDK transport attempt. PostgreSQL execution
includes setting the statement deadline and executing the query, not a separate pool-wait/row-consumption timer.
Connection-event counters are separate from stage duration: a failed first execution and a successful retry produce both stage samples plus `retrying` and `succeeded_after_retry` connection events.
Redis `eval` measures a command, while the exporter measures Redis server health. Outside a search flow, stage
labels use `flow=other`. No image/model/data version values are added to metric labels.

Python platform/GC collectors are included. Linux `/proc` process CPU/RSS metrics may be absent on Windows and are
not host/container resource limits. Event-loop lag, separate DB pool saturation, token/cost accounting, feature-data
freshness/coverage, production-like size/performance measurements and continuous profiling remain follow-up work.

### Exported histogram series and label values

Each histogram family exports `<name>_bucket{le="..."}`, `<name>_sum` and `<name>_count`. `le` is an extra bucket
label. For example, `search_stage_duration_seconds_count` counts measured stages, while
`search_stage_duration_seconds_sum` is elapsed seconds. The count-distribution families intentionally export
`search_candidates_count_bucket`, `search_candidates_count_sum`, **`search_candidates_count_count`**, and corresponding
`search_results_count_*` series. The doubled `_count_count` suffix is the number of measured lists, not list size.
The client may also expose creation timestamps as `_created`; these are Unix seconds and are not event counts.

| Label | Values / owner |
|---|---|
| `method` | GET, POST, PUT, PATCH, DELETE, HEAD, OPTIONS, TRACE, CONNECT; other methods become OTHER |
| `route` | Registered full path templates; unregistered paths become `__unmatched__` |
| Operation `flow` | `integrated`, `input-pattern`, `results`; stage timers outside those scopes use `other` |
| HTTP `status` | HTTP status as a string; synthetic 499 for unfinished cancellation |
| Operation `status` | `ok`, `needs_clarification`, `invalid_request`, `not_found`, `failed`, `error`, `cancelled`; unexpected result types use `unknown` |
| Duration `stage` | `metadata_extraction`, `intent_resolution`, `query_preparation`, `feature_assembly`, `image_shape`, `candidate_search`, `query_candle_load`, `reranking`, `openai_request`, `redis_eval`, `postgres_execute` |
| Stage `outcome` | `ok`, `error`, `cancelled` |
| Idempotency `stage` | `input-pattern`, `results`; other stage values collapse to `other` |
| Idempotency `outcome` | `acquired`, `completed`, `in_progress`, `key_reused`, `store_unavailable`, `completion_lost` |
| Progressive error `code` | `IDEMPOTENCY_KEY_REQUIRED`, `INVALID_IDEMPOTENCY_KEY`, `REQUEST_IN_PROGRESS`, `IDEMPOTENCY_KEY_REUSED`, `IDEMPOTENCY_STORE_UNAVAILABLE`, `FEATURE_VERSION_MISMATCH`, `CONTEXT_SCHEMA_VERSION_MISMATCH`, `SEARCH_OPTIONS_MISMATCH`, `OTHER` |
| PostgreSQL connection `outcome` | `retrying`, `succeeded_after_retry`, `failed` |
| PostgreSQL `retry_attempt` | `0`, `1` |
| PostgreSQL `operation` | `market_symbol_find_by_symbol`, `market_symbol_find_by_base_asset`, `market_data_get_candles`, `candidate_search` |
| Warning `code` | Values of the existing [WarningCode contract](../../../../../app/shared/enums.py); no free-form warning message |

Finite duration buckets: `0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 30, 60, 120` seconds.
Response byte buckets: `1024, 8192, 65536, 262144, 1048576, 4194304, 16777216`.
Candidate count buckets: `0, 1, 5, 10, 25, 50, 100, 250, 500, 1000`; result count buckets: `0, 1, 5, 10, 25, 50, 100`.
Every histogram also includes `+Inf`. Labelled children may be absent until their first event; absence is not
necessarily zero traffic or a failed collector. The scrape result's `up` is produced by Prometheus, not `/metrics`.

Additional client collectors include `python_info` (gauge 1 with implementation/version labels),
`python_gc_objects_collected_total`, `python_gc_objects_uncollectable_total`, `python_gc_collections_total`
(counters with `generation`). Linux process collectors can expose `process_cpu_seconds_total` (CPU seconds),
`process_resident_memory_bytes`, `process_virtual_memory_bytes`, `process_start_time_seconds` (Unix start time),
`process_open_fds` and `process_max_fds` (descriptor counts). Platform-dependent absence must not be presented as zero.


## 4. Shared source ownership and production acceptance

| Area | Owner |
|---|---|
| Search server | `/metrics` authentication, metric names/units/application labels, JSON schema, environment/execution identity settings |
| Main-server repository | Shared dashboard/rule sources, environment renderer, local collection hookup |
| Central deployment | Pinned validated source SHA, actual targets/secrets/network, production stdout collection, retention/storage/notification delivery |

Follow the main server's `DOCS/ko/deploy/PRODUCTION_MONITORING_ko.md` and `SEARCH_MONITORING_ko.md`.
Shared sources are its `monitoring/grafana/dashboards/search-engine.json` and `monitoring/prometheus/alerts.yml`,
generated by `monitoring/render.py`. This search repository's `monitoring/grafana/search-engine.json` and rule examples
are instrumentation references. Do not overwrite shared dashboards/rules with them or create a second production renderer.

The shared dashboard UID is `<DASHBOARD_PREFIX>-search-engine`: locally `weasel-local-search-engine`, with the
production prefix chosen centrally. Shared Grafana datasource UIDs are `prometheus` and `loki`; URLs/credentials are
centrally injected. `ENVIRONMENT` fixes query/alert scope so All does not merge environments. `ALERT_PREFIX`
separates environment-specific alert names. Actual scrape targets must carry the same environment value.

1. Use the main server's `monitoring/local/Connect-SearchMonitoring.ps1` and start/verification procedures locally.
   Search repository `monitoring/local/` examples explain Windows-host file collection; do not copy them into production.
2. Inject the production fragment in [monitoring configuration](../CONFIGURATION.md), dependencies and secrets into the
   deployed search image. Assign per-process targets, instance identities and slots; do not scrape one load-balanced address.
3. Set service/environment/instance/deployment_slot on Prometheus targets. `external_labels` alone does not create
   labels for local stored queries. Collector configuration owns metric environment/instance/slot labels.
4. Production Alloy unwraps the container stdout envelope before parsing Python JSON. Preserve `@timestamp` and
   service/environment/instance/deployment_slot/level. Keep request_id queryable only, without indexing raw URLs,
   request IDs or user IDs as labels.
5. Confirm authenticated collection, actual HTTP/operation/stage samples and correlated JSON logs. Selecting blue/green
   must not mix slots or environments; healthy traffic in one slot must not dilute another slot's failure ratio.
   Queries without samples validate syntax only. Test failure/recovery against an isolated target.
6. Central deployment verifies retention, storage budgets, container log rotation, notification receivers and target
   registration/removal during deployment. Local three-day retention and Windows paths are not production defaults.

Starter rules alert on scrape failure for two minutes and HTTP/actual-operation failure ratios over 5% for five minutes
with at least 20 events in the previous five minutes. needs_clarification/invalid_request/not_found are not technical
failures. Generate deployed rules from the main-server environment-specific sources; central deployment settles thresholds.
Missing target registration, external availability and DB/Redis readiness are not guaranteed by these rules.
Distributed tracing and external notification delivery remain separate follow-up scope.

Run search reference rule regressions from this repository root:

```powershell
docker run --rm --network none --read-only --tmpfs /tmp --mount "type=bind,source=$($PWD.Path)/monitoring/prometheus,target=/rules,readonly" --workdir /rules --entrypoint /bin/promtool prom/prometheus:v3.14.0 test rules alerts.test.yml
```

[Korean counterpart](../../../../ko/search-engine/monitoring/integration/MAIN_SERVER_INTEGRATION_ko.md)
