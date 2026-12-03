# Full Codebase Refactoring Audit and Progress Record

Korean document: [전체 코드베이스 리팩터링 검수 및 진행 기록](../../ko/refactoring/FULL_CODEBASE_REFACTORING_ko.md)

## 1. Purpose and Current Status

This living document records the maintainability and code-quality audit of the entire Search Engine Server. It tracks the original review plan, findings by phase, policy decisions, implemented changes, verification evidence, and remaining work. Existing functional documents describe the current contract; this document preserves the refactoring rationale and progress that led to it.

| Item | Current value |
| --- | --- |
| Project | `catchnexttrading` / `analyze` |
| Service | Search Engine Server |
| Working branch | `refactor/cohesive-subpackages` |
| Progress | Primary Phases 1-6, follow-up remediation, functional module packaging, and mixed-responsibility class separation are complete locally |
| Completed | Contract/domain hardening, provider and timeout boundaries, candidate/ranking correctness, image/OCR failure boundaries, service-layer restructuring, API/application assembly hardening, feature-owned models/ports/adapters, and calculation/mapping/checkpoint/assembly boundaries |
| Next | No remaining finding in the scoped responsibility separation; representative production measurements and inactive OpenAI paths require separate policy |
| Latest verification | Regression: `567 passed, 5 skipped`; isolated PostgreSQL/Redis integration: `5 passed`; one existing cache warning per run |
| Last updated | 2026-09-11 |

Current package boundaries, model ownership, inputs/outputs and dependency rules are defined in [the code structure guide](../search-engine/code/CODE_STRUCTURE.md). Functional packaging and responsibility separation have passed local verification. These local results do not establish deployment readiness or the complete frontend/Spring/search-server flow.

The default full suite passed 567 tests and skipped five integration tests without isolated-service variables. A separate run of `scripts/run_integration_tests.py` started isolated PostgreSQL 18 and Redis 8.2 containers and passed all five integration tests, then removed those containers. Each run reported the pre-existing pytest cache-directory warning. Ruff lint/format checks passed. The complete OpenAPI definition and 11 captured integrated/input/results response snapshots match the pre-class-refactor baseline. Calculation formulas, identity/option policy and SQL bodies remain unchanged. Five package-boundary tests guard adapter direction, shared-value independence, import cycles, ranking independence from wire contracts and orchestration independence from concrete adapters. Nineteen additional test cases cover these new boundaries, response mapping, weight validation, checkpoint binding/restoration, early failure and response isolation.

The responsibility split moves external result construction out of `RankingService` into application mapping; request resolution now returns an internal failure outcome. `SearchCheckpointBuilder` owns context/input-pattern construction and V2 option binding, while `QueryCandleLoader` owns deferred DB candle restoration. `AnalysisService` and `QueryPreparationService` receive their collaborators explicitly; default construction and adapter selection live in `bootstrap.py`. Query-source selection, feature assembly and candidate execution retain their cohesive responsibilities without additional wrappers.

Historical phase record (2026-08-24): Phase 4-A, 4-B, and the first Phase 5 lifecycle batch are recorded in commits `7165cc8`, `e9fd1ff`, and `79fa2d7`. The remaining Phase 5 service split and Phase 6 application assembly are recorded in `811e715` and `85952d5`. Final candidate backfill, invalid-candle failure conversion, and compatibility-delegate removal are recorded in `33bfab8`. That earlier branch was pushed and tracked in pull request #8 against `develop`.

## 2. Goals and Principles

This audit is not a style-only cleanup. It first removes structures that can cause contract drift, invalid search behavior, unbounded external I/O, hidden failures, wasted shared resources, or fragile maintenance boundaries.

- Do not change Spring-owned authentication, billing, durable search state, or user data responsibilities.
- Validate external JSON at the Pydantic boundary and keep it separate from internal calculation objects.
- Define settled policy values once and use them consistently in schemas, services, prompts, and documents.
- Do not silently guess inputs that materially affect search quality. Return `needs_clarification` or a structured error when input is unusable.
- Translate expected provider and repository failures into typed internal errors without swallowing programming defects.
- Keep blocking work off the ASGI event loop and bound concurrency and time budgets.
- Add regression tests for behavior changes and keep English and Korean contract documents synchronized.

Risk levels are interpreted as follows.

| Risk | Meaning |
| --- | --- |
| High | Can break an external contract, produce incorrect search results, use unbounded resources, duplicate execution, or conceal an outage |
| Medium | Can violate invariants, create environment drift, increase regression risk, or waste latency/cost |
| Low | Duplication, naming ambiguity, unclear ownership, or increased test/debugging difficulty |

## 3. Original Six-Phase Plan

The directory names in this historical plan reflect the original layout; use the code structure guide for current locations.

The order follows data from the external boundary through foundation and orchestration layers into search algorithms. Later quality decisions are trustworthy only after earlier contracts and invariants are stable.

| Phase | Scope | Why this order | Status |
| --- | --- | --- | --- |
| 1 | `app/api`, `app/schemas`, external contracts, domain input invariants | Stop invalid input and contract drift before auditing internal behavior | Complete, including blank `request_id` follow-up |
| 2 | `app/core`, `app/clients`, `app/repositories`, configuration and external I/O | Establish shared timeout, error, and connection policies | `APP_ENV`, market identity, repository contracts, and PostgreSQL pooling follow-up complete |
| 3 | Repositories, concurrency, PostgreSQL/Redis boundaries, and idempotency | Stabilize persistence and execution ownership before analysis decisions | Complete |
| 4-A | General features, candidate lookup, similarity, and reranking | Verify data integrity, scoring correctness, and deterministic ordering | Numeric helper semantic review and selective centralization complete |
| 4-B | Image input, OCR, chart region, and candle-shape extraction | Define quality gates and maintainable preprocessing boundaries | Preprocessing measurement/sharing and public test-seam follow-up complete |
| 5 | Service layer: symbol resolution, progressive execution, and `AnalysisService` | Remove orchestration duplication and inconsistent failure handling | Complete |
| 6 | API and application assembly, lifecycle, readiness, CORS, and final integration | Verify HTTP boundaries and deployment behavior after service refactoring | Complete |

## 4. Settled Policy Decisions

| Decision | Settled behavior |
| --- | --- |
| Meaning of `top_k` | Final number of results returned to the caller |
| Allowed result counts | Only `10`, `20`, or `30` |
| Internal candidate count | `top_k * 10`, yielding `100`, `200`, or `300` |
| Unknown fields | Rejected by external request and response models |
| JSON naming | Preserve established Spring progressive aliases; use snake_case internally in Python |
| Search duration | Maximum 60-second end-to-end I/O budget |
| Encoded image size | Maximum 8 MiB, also enforced defensively at the search-server boundary |
| Decoded image size | Maximum 12,000,000 pixels and 4096px per side |
| Shape quality | Do not search when `quality_score < 0.35`; exactly `0.35` is allowed |
| Low-quality full image | Return `needs_clarification`, `missing_fields=["image"]`, and `low_image_quality` |
| User message | `이미지 품질이 저조합니다. 다른 이미지를 선택해 주세요.` |
| Unknown image candle count | Without an explicit window and a reliable estimate, stop extraction; never probe or default to 48 |
| Extraction failure | Return `needs_clarification`, `missing_fields=["image"]`, and `image_candle_extraction_failed` |
| Extraction failure user message | `이미지로부터 차트 특징을 추출하지 못했습니다. 이미지를 다시 첨부해 주세요.` |
| Active provider path | Current configuration uses `local_ocr` metadata and heuristic intent; inactive OpenAI implementation is intentionally deferred |
| Application environments | `local`, `test`, `development`, `staging`, and `production`; `dev`, `stage`, and `prod` normalize to their canonical names, and every other value fails startup |
| PostgreSQL pool | Per-process minimum 1, maximum defaults to `SEARCH_MAX_CONCURRENCY`, 5-second acquisition timeout; opened/closed by FastAPI lifespan and used for the real readiness probe |

## 5. Phase 1: External API Contracts and Schemas

### Findings

| Risk | Problem | Impact |
| --- | --- | --- |
| High | `top_k` allowed `1..3000`, conflicting with the final-result policy | Oversized candidate/response work and Spring contract drift |
| High | Candidate multiplier was hard-coded as 5 instead of the settled factor of 10 | Recall and resource policy could differ by path |
| High | Only some external models used `extra="forbid"` | Misspelled or obsolete fields could be silently ignored |
| High | `model_copy(update=...)` bypassed Pydantic validation | OpenAI/heuristic updates could enter the pipeline without contract checks |
| Medium | Naive datetimes, inverted ranges, NaN, and Infinity were insufficiently rejected | Range errors, unstable canonical hashes, and database comparison defects |
| Medium | `window_size` was not checked against feature-vector length | Invalid progressive contexts could be reused |
| Medium | All rerank weights could be zero | Meaningless score configuration was accepted |
| Medium | Required `request_id` accepted an empty string | Tracing and logical-request identity could be lost or become ambiguous |
| Medium | Candle/window/candidate domain construction had weak invariants | Invalid state failed late in search/ranking |
| Low | External and internal objects were both named `CandidateListing` | Import and ownership ambiguity |

### Implemented Improvements

- Added a shared strict `ContractModel` with `extra="forbid"` and `allow_inf_nan=False`.
- Restricted `top_k` to `10/20/30`, preserving the default of 20.
- Added a shared trimmed, non-empty `RequestId` contract across integrated and progressive request/response models.
- Enforced `candidate_pool_size == top_k * 10` in the domain model.
- Aligned OpenAI prompts and JSON schemas with the same result-count policy.
- Preserved established Spring camelCase progressive aliases and `by_alias=True` serialization.
- Required timezone offsets, normalized datetimes to UTC, and validated range order.
- Validated supported window sizes and `featureVector length == window_size * 4`.
- Required at least one positive rerank weight and finite numeric fields.
- Added OHLC, time, dimension, and numeric invariants to `Candle`, `WindowFeature`, and `CandidateSegment`.
- Renamed the internal object to `CandidateListingRecord` and normalized internal mutable sequences to tuples.
- Set canonical JSON to `allow_nan=False`.
- Replaced unchecked Pydantic updates with dump → update → `model_validate`.

Current disposition: all Phase 1 findings, including the follow-up blank-`request_id` contract, are resolved. Request identifiers are trimmed and empty values are rejected across integrated and progressive contracts.

Primary code: [analysis.py](../../../app/contracts/search.py), [market models](../../../app/market_data/models.py), [pattern models](../../../app/candle_features/models.py), [search models](../../../app/similarity_search/models.py), [canonical.py](../../../app/core/canonical.py), [search_intent.py](../../../app/search_intent/resolution.py)

Verification covers unknown fields, result limits, timezone/range errors, non-finite values, feature dimensions, domain invariants, and validation after internal updates.

Tests: [test_contract_validation.py](../../../tests/test_contract_validation.py), [test_canonical.py](../../../tests/test_canonical.py), [test_search_intent.py](../../../tests/test_search_intent.py), [test_candidates.py](../../../tests/test_candidates.py)

## 6. Phase 2: Core, Client, and Repository Foundation

### Findings

| Risk | Problem | Impact |
| --- | --- | --- |
| High | PostgreSQL had no statement timeout tied to the remaining request budget | Slow queries could hold workers for too long |
| High | Source-candle reads had no row cap | Broad ranges could consume excessive rows and memory |
| High | OpenAI clients were created per extractor/request | Lost connection-pool reuse and repeated connection cost |
| High | Provider/repository failures were mixed with general exceptions | Outages and code defects were hard to distinguish or were concealed |
| High | Source-candle reads used only symbol and ignored the resolved exchange and market type | Query features could be built from a different market than the user's resolved source chart |
| Medium | Backend names, timeout relationships, timezone, and other settings lacked startup validation | Bad deployment configuration failed only on a request |
| Medium | `APP_ENV` accepted arbitrary non-empty text | A production typo could select local environment precedence and bypass production-only startup checks |
| Medium | API keys and database/Redis passwords could appear in settings repr | Secret exposure in logs or debugging output |
| Medium | Production/local database fallback boundaries were unclear | Cross-environment data source mistakes |
| Medium | Redis and PostgreSQL did not know the overall remaining search budget | Child I/O could continue beyond the parent request budget |
| Medium | PostgreSQL opened and closed a physical connection for every repository operation | Concurrent searches repeatedly paid connection setup cost and increased database load |
| Low | Interval-duration mappings were duplicated | Paths could drift when intervals changed |
| Low | Repository base classes used `NotImplementedError` and PostgreSQL symbol-query behavior lacked direct tests | Implementation drift was discovered only at runtime and important SQL identity behavior lacked regression coverage |

### Implemented Improvements

- Added startup validation in `Settings.__post_init__` for backends, prefixes, timezone, timeouts, ratios, TTLs, and resource limits.
- Required OpenAI timeouts below the 60-second overall budget and idempotency in-progress TTLs of at least 60 seconds.
- Marked secret fields `repr=False`, normalized empty strings, and separated local/production database environment precedence.
- Added typed provider/repository timeout, unavailable, invalid-response, and result-limit errors in [external_io.py](../../../app/shared/external_io.py).
- Added a reusable app-scoped [OpenAIClient](../../../app/adapters/openai_client.py) managed by application lifespan.
- Converted missing output, invalid JSON, and non-object OpenAI payloads to `ProviderInvalidResponse`.
- Opened PostgreSQL connections read-only and bounded connection/query timeouts by the remaining request budget.
- Translated driver failures to `RepositoryTimeout` or `RepositoryUnavailable`.
- Limited source candle reads to `DATABASE_MAX_SOURCE_CANDLES + 1` and explicitly failed above the default limit of 3000.
- Checked the remaining budget before Redis commands and added structured idempotency failure logs.
- Consolidated interval lengths in [intervals.py](../../../app/market_data/intervals.py).
- Source-candle reads now require the catalog-resolved symbol, exchange, and market type in both integrated and progressive flows; PostgreSQL no longer applies a symbol-only market priority.
- Replaced remaining `NotImplementedError` repository bases with structural `Protocol` contracts and added direct PostgreSQL market-symbol SQL/row and source-market identity tests.
- `APP_ENV` now accepts only the settled values and aliases. `staging` and `production` use production database precedence and require a database URL for the auto backend.
- One PostgreSQL connection pool per process is shared by all three repositories and readiness. Defaults are minimum 1, maximum `SEARCH_MAX_CONCURRENCY`, and a 5-second acquisition timeout, all configurable by environment.
- FastAPI lifespan opens and closes the pool. Acquisition uses the smaller of the configured timeout and remaining request budget, and exhaustion becomes `RepositoryTimeout`.

Current disposition: timeout, secret redaction, canonical JSON, provider reuse, error boundaries, exact source-candle market identity, structural repository contracts, `APP_ENV` validation, and PostgreSQL pooling are all resolved. PostgreSQL and Redis runtime readiness both probe their real shared connections. The inactive OpenAI adapters still contain a defensive invalid-timezone fallback, but active application construction rejects an invalid timezone before adapter creation; changing that inactive path remains deferred.

Primary code: [config.py](../../../app/core/config.py), [openai_client.py](../../../app/adapters/openai_client.py), [postgres.py](../../../app/adapters/postgres.py), [redis.py](../../../app/adapters/redis.py), [market read contracts](../../../app/market_data/ports.py), [PostgreSQL candle adapter](../../../app/market_data/adapters/postgres_candles.py)

Verification covers setting boundaries and secret repr, OpenAI reuse/error translation, PostgreSQL timeout/read-only/close behavior, row limits, and Redis fail-closed behavior.

Tests: [test_config.py](../../../tests/test_config.py), [test_openai_client.py](../../../tests/test_openai_client.py), [test_openai_metadata.py](../../../tests/test_openai_metadata.py), [test_postgres.py](../../../tests/test_postgres.py), [test_redis.py](../../../tests/test_redis.py), [test_progressive_idempotency.py](../../../tests/test_progressive_idempotency.py)

## 7. Phase 3: Service Orchestration and Concurrency

### Findings

| Risk | Problem | Impact |
| --- | --- | --- |
| High | No 60-second budget covered the entire search | Queue, OCR, database, and provider time could exceed policy in aggregate |
| High | Blocking search threads and child I/O did not share one deadline | Thread and external calls could each run too long |
| High | Broad service-level `Exception` handling treated code defects as repository failures | Defects could become `failed` responses or empty results |
| Medium | OpenAI lifetime was not tied to FastAPI application lifetime | Connection policy differed across endpoints |
| Medium | Request IDs did not cross thread and child-I/O boundaries | Stage latency and failure correlation was difficult |
| Medium | Internal Pydantic updates bypassed validators | Invariants could break in the middle of orchestration |

### Implemented Improvements

- Added a monotonic 60-second deadline and request-ID context in [deadline.py](../../../app/core/deadline.py).
- `SearchTaskRunner` establishes that context before bounded thread execution; limiter queue time is included in the budget.
- OpenAI, PostgreSQL, Redis, and OCR use the smaller of their local timeout and the overall remaining budget.
- Kept blocking search off the event loop with `anyio.to_thread.run_sync` and `CapacityLimiter`.
- FastAPI lifespan now owns reusable OpenAI and Redis clients.
- Integrated, input-pattern, and results endpoints use the same app-scoped client and runner.
- Service code catches only expected `RepositoryError` failures instead of hiding unrelated defects.
- Provider/repository logs include `request_id`, `failure_stage`, `error_type`, and `elapsed_ms`.
- Idempotency payloads reject non-standard JSON and Redis ownership failure remains fail-closed.

Primary code: [concurrency.py](../../../app/core/concurrency.py), [deadline.py](../../../app/core/deadline.py), [main.py](../../../app/main.py), [analysis.py](../../../app/api/analysis.py), [analysis_service.py](../../../app/application/analysis_service.py)

Verification covers deadline lifecycle, remaining time, concurrency limits, context propagation, child-I/O budgets, expected repository failures versus programming defects, and progressive idempotency regressions.

Phase 3 cumulative suite: `228 passed, 1 skipped`.

## 8. Phase 4: Image Input, OCR, Shape Extraction, and Module Boundaries

### Findings

| Risk | Problem | Impact |
| --- | --- | --- |
| High | The search server had no encoded/decoded image limit | Upstream bypass or misconfiguration could consume excessive CPU and memory |
| High | Interpolation could fill points and allow search below quality 0.35 | Results could be based on very little direct detection evidence |
| High | A low-quality tail patch could replace usable database input | Reliable DB features could be degraded by uncertain image features |
| High | Low overall OCR confidence could still confirm OCR-only metadata | Search could use a misread symbol, interval, or date range |
| Medium | RapidOCR was repeatedly initialized without an inference policy | Repeated startup cost and native-runtime contention |
| Medium | Raw OCR exceptions appeared in warnings | Internal environment leakage and poor failure classification |
| Medium | OCR debug filenames were fixed | Concurrent requests could overwrite one another |
| Medium | Colored, monochrome, and fallback price normalization differed | Equivalent shapes could produce path-dependent features |
| Low | `chart_shape.py` was about 1715 lines with many responsibilities | Large change radius and difficult isolated testing |

### Implemented Improvements

#### Image Limits

- Stream multipart input through Starlette's standards-based parser while independently enforcing the actual body-size limit, including requests without `Content-Length`.
- Limit the image part to 8 MiB with 1 MiB of multipart overhead and read uploaded parts in bounded chunks.
- Accept only JPEG or PNG signatures and reject an explicitly supplied MIME type when it does not match the detected format.
- Read PNG/JPEG dimensions before decode and reject more than 12,000,000 pixels or 4096px on either side.
- Return `413` with `MULTIPART_BODY_TOO_LARGE`, `IMAGE_TOO_LARGE`, or `IMAGE_DIMENSIONS_TOO_LARGE`.
- Keep the defensive internal check even though frontend and Spring share the same 8 MiB policy.

#### Low-Quality Search Stop

- Centralized the policy in [shape_quality.py](../../../app/chart_interpretation/shape/shape_quality.py).
- `quality_score < 0.35` or the absence of both an actual region detection and an explicit layout fallback makes the result unusable. A fallback remains separately identified and is usable only when its extraction evidence passes the same quality threshold.
- Full image fallback stops before candidate search and returns `needs_clarification`, `missing_fields=["image"]`, `low_image_quality`, and `이미지 품질이 저조합니다. 다른 이미지를 선택해 주세요.`
- Low-quality tail patches are skipped while usable database input is preserved.

#### Unknown Candle Count and Extraction Failure

- An explicit `search_options.window_size` from Spring remains authoritative.
- Without an explicit window, the extractor requires reliable badge, periodic, temporal, or pixel count evidence and no longer probes a blind 48-candle window.
- If the count remains unknown, extraction stops before shape strategy execution and candidate search.
- An unknown count or otherwise unusable legacy extraction returns `needs_clarification`, `missing_fields=["image"]`, `image_candle_extraction_failed`, and `이미지로부터 차트 특징을 추출하지 못했습니다. 이미지를 다시 첨부해 주세요.`

#### OCR Confidence and Resource Lifetime

- Below-threshold local OCR no longer confirms OCR-only symbol, interval, date range, asset/instrument/product, or candle count.
- Structured metadata explicitly supplied by Spring is preserved; hybrid mode may invoke OpenAI for remaining fields.
- Reuse a lazy singleton RapidOCR engine with separate initialization and inference locks.
- Bound inference-lock waiting by the overall remaining search budget.
- Translate dependency and execution failures to `OcrRuntimeError` and expose only safe fixed warning text.

#### Runtime Failure Boundaries and Region Telemetry

- The public local-OCR and image-shape extraction boundaries convert unexpected post-inference/OpenCV failures into safe fixed warnings instead of leaking raw exceptions or producing an unclassified HTTP 500.
- Failure logs retain only request ID, failure stage, exception type, and elapsed time at this boundary.
- Shape extraction now carries region method, confidence, and layout-fallback state through binned, colored, monochrome, and normalization paths.
- `chart_region_detected` means an actual grid/color region detector succeeded; `chart_region_fallback_used` separately records layout fallback. High-quality fallback evidence remains usable without falsifying detection telemetry.
- Write debug crops into request-unique `ocr-{uuid}` directories and verify write success.

#### Responsibility Split and Calculation Consistency

The first split still left roughly 1194 lines and several responsibilities, so a structural follow-up was completed on 2026-08-24. After adding the explicit runtime boundary, `chart_shape.py` is a 263-line public facade and orchestration module, down from roughly 1715 lines.

| Module | Responsibility | Size |
| --- | --- | --- |
| [chart_shape.py](../../../app/chart_interpretation/shape/chart_shape.py) | Safe runtime boundary, image decode, strategy order, window selection, quality calculation, public API | 263 lines |
| [candle_detection.py](../../../app/chart_interpretation/image/candle_detection.py) | Shared color preparation, mask sufficiency, monochrome foreground | ~109 lines |
| [image_candle_count.py](../../../app/chart_interpretation/image/image_candle_count.py) | Colored, monochrome, x-profile, periodic counts and visible x-range | ~366 lines |
| [shape_sampling.py](../../../app/chart_interpretation/shape/shape_sampling.py) | Binned sampling, point models, buckets, outliers, interpolation, normalization | ~582 lines |
| [shape_fallbacks.py](../../../app/chart_interpretation/shape/shape_fallbacks.py) | Legacy colored and monochrome fallback strategies | ~345 lines |
| [candle_masks.py](../../../app/chart_interpretation/image/candle_masks.py) | Color candidates, polarity, component/overlay cleanup, explicit package API | ~422 lines |
| [candle_count.py](../../../app/chart_interpretation/shape/candle_count.py) | Merge pixel, badge, and temporal count evidence | ~101 lines |
| [shape_normalization.py](../../../app/chart_interpretation/shape/shape_normalization.py) | Feature-point interpolation and the shared image price curve | ~110 lines |
| [shape_quality.py](../../../app/chart_interpretation/shape/shape_quality.py) | Quality threshold, region telemetry, usability, and user message | 42 lines |

- Removed re-export of more than 20 mask-private helpers from `chart_shape.py` and added a small explicit package API to `candle_masks.py`.
- Updated OCR and unit tests to depend on the module that owns each behavior instead of facade-private implementation details.
- Changed shape-point interpolation to linear neighbor traversal, matching feature-point interpolation.
- A local repeated measurement on a synthetic 1404×648 JPEG averaged about 1.77ms for decode and 36.18ms for chart-region analysis, making region analysis about 20.4 times more expensive. This is a relative boundary-selection measurement, not an operational SLA.
- `ImageCandlePreprocessing` lazily caches the 48-window region and trim-specific color detections for one decoded image. Shape and local OCR visible-range, periodic-count, and colored/monochrome/x-profile count paths share it, reducing up to five identical probe-region calculations to one.
- Cross-sharing the decoded image between OCR and shape was not introduced: saving roughly 1.77ms did not justify widening extractor contracts and image lifetime.
- Added explicit package APIs for pure candle-count and shape-bucketing algorithms plus a runtime-failure injection seam, removing eight direct private-helper accesses from image tests.
- Phase 4-A/4-B follow-up focused verification: `139 passed`
- Phase 4-B image/OCR/service focused verification: `119 passed`
- Full suite after this batch: `253 passed, 1 skipped`
- Unknown-count/image-reattachment focused verification: `83 passed`
- Full suite after the settled extraction-failure policy: `256 passed, 1 skipped`
- Unified colored, monochrome, and fallback paths on the same image price curve.
- Extracted bucket decisions into helpers; no new-module function retains estimated branch complexity of 15 or higher.
- Removed duplicate candle-count and interval-duration implementations.

Verification covers encoded/pixel/side limits and 413 codes, quality 0.34 rejection and 0.35 acceptance, unknown count rejection without a 48-candle probe, the image-reattachment contract, tail-source preservation, low-confidence OCR behavior, engine reuse/error translation, unexpected runtime failure conversion, actual-region versus fallback telemetry, unique debug paths, and normalization equivalence.

- Structural follow-up focused tests: `25 passed`
- Phase 4 cumulative full suite: `243 passed, 1 skipped`

Tests: [test_image_input.py](../../../tests/test_image_input.py), [test_shape_quality.py](../../../tests/test_shape_quality.py), [test_shape_normalization.py](../../../tests/test_shape_normalization.py), [test_ocr_runtime.py](../../../tests/test_ocr_runtime.py), [test_chart_metadata_ocr.py](../../../tests/test_chart_metadata_ocr.py), [test_analysis_search.py](../../../tests/test_analysis_search.py)

## 9. Phase 4-A Follow-up: Candidate Integrity and Deterministic Ranking

The first Phase 4-A implementation batch now enforces the following current behavior.

- `CandidateSegment` accepts only supported fixed windows whose candle count exactly matches `window_size`; candle open times must start at the candidate boundary and remain contiguous at the declared interval.
- PostgreSQL candidate candle batch reads exclude incomplete or gapped windows and emit a request-scoped structured log with the excluded count.
- Candidate ordering is deterministic. The requested interval wins exact distance ties, followed by stable identity/time keys; exact final score and distance ties preserve that repository order.
- Reranking rejects feature-version, window-size, and dimension mismatches instead of truncating to the shorter vector or component series.
- The per-candle component stride uses `PER_CANDLE_FEATURE_COUNT`, and raw volume/volatility series are explicitly resampled before strict comparison.
- `quote_volume` distinguishes missing data (`None`) from a real zero. Missing quote volume disables quote-volume metadata/scoring instead of substituting unit-incompatible base volume.
- PostgreSQL row conversion preserves quote-volume `NULL`, while development fixtures continue to provide explicit quote-volume values.

Regression coverage includes complete and incomplete PostgreSQL candidate windows, requested-interval tie priority, feature window/version mismatch, exact ranking ties, missing quote volume, and zero quote volume.

- Focused domain/candidate/ranking verification: `34 passed`
- Candidate/ranking/API/progressive verification after tie-policy correction: `84 passed, 1 skipped`
- Full suite after this batch: `249 passed, 1 skipped`

The Phase 4-A follow-up compared edge-case semantics. Identical `clamp` and linear `slope` implementations now live in [numeric.py](../../../app/shared/numeric.py). Min-max normalization remains separate because the candle-feature path rejects empty input while ranking returns an empty list. OpenAI intent wording remains explicitly deferred while the active backends are `local_ocr` and heuristic.

## 10. Phase 5 Service-Layer Audit and Implementation

The previous-session service-layer audit produced the following findings. The current disposition was rechecked against the repository on 2026-08-24 rather than copied from conversation history.

### Findings

| Risk | Problem | Impact |
| --- | --- | --- |
| High | API routes rebuilt the full service/repository/provider graph through `create_analysis_service()` per request | Repository caches and connection-capable provider resources could not survive across requests, increasing setup cost and lifecycle inconsistency. |
| High | Progressive `/results` swallowed DB query-candle reload failures as an empty list | A database outage could be returned as a misleading normal response with invalid zeroed rerank components. |
| High | Expected metadata-provider, market-symbol repository, and ranking failures had inconsistent domain/HTTP outcomes | Predictable operational failures could become unclassified HTTP 500 responses or inconsistent domain states. |
| High | Integrated and progressive flows duplicated candidate lookup, empty-result handling, error mapping, and reranking | The two public flows could regress into different search and failure semantics. |
| Medium | Required-scope checks happened after DB/image query preparation | Requests that would ultimately be rejected could still consume OCR, feature-extraction, and database work. |
| Medium | Backend and provider configuration errors appeared on the first request | Invalid deployments could report startup success and fail only after accepting traffic. |
| Medium | Image-tail patching accepted enough points without enforcing shape quality | Low-confidence image evidence could replace or extend reliable database-derived input. |
| Medium | Global DB/image min-max mapping did not guarantee continuity at the tail splice | The first appended image point could jump unnaturally from the final authoritative DB point. |
| Medium | Quote/market priority, interval duration, and option mapping policies were duplicated | Equivalent requests could resolve differently after future changes to only one copy. |
| Low | `_backend_warnings()` declared `list[str]` although it returned `list[WarningMessage]`; relevant helpers lacked types | Static analysis and refactoring could rely on false interface assumptions. |
| Low | `AnalysisService` owned nine dependencies plus request interpretation, source selection, fallback, search, and response mapping | One class had too many reasons to change, expanding regression scope and making isolated tests difficult. |

### Implemented Improvements

The first policy-independent Phase 5 batch removes per-request construction of the service/provider/repository object graph.

- `create_app()` constructs one `AnalysisService` from the same validated `Settings` and shared OpenAI client used by application lifecycle resources.
- The service is stored on `app.state`, and all integrated/progressive routes retrieve that instance instead of invoking the factory per request.
- Repository/provider configuration errors now surface during application creation rather than on the first search request.
- Repository-owned caches and future reusable pools can survive across requests.
- `_backend_warnings()` now declares its actual `list[WarningMessage]` return type.

- Lifecycle/API/progressive focused verification: `88 passed, 1 skipped`
- Full suite after this batch: `254 passed, 1 skipped`

The second Phase 5 batch makes expected service failures explicit without hiding programming defects.

- A typed metadata-provider failure returns `status=failed` with `metadata_extraction_failed`. A metadata extractor warning is fatal only when no complete structured metadata fallback remains; usable request/filename metadata continues with the warning preserved.
- Market-symbol repository failures return `market_symbol_lookup_failed` instead of an unclassified 500.
- Progressive `/results` no longer converts a query-candle reload `RepositoryError` to an empty list. It returns `status=failed` with `market_data_lookup_failed`.
- Integrated and progressive expected `RankingDataError` failures return `status=failed` with `ranking_failed`.
- Unexpected metadata, repository, and ranking `RuntimeError` defects continue to propagate rather than being mislabeled as operational failures.

- Structured-failure/API/progressive focused verification: `83 passed, 1 skipped`
- Full suite after this batch: `266 passed, 1 skipped`

The third Phase 5 batch removes the duplicated integrated/progressive candidate execution flow.

- `SearchExecutionService` now owns candidate lookup, feature-table and repository failure conversion, empty-candidate handling, lazy query-candle loading, reranking, and final `top_k` truncation.
- Integrated and progressive flows prepare their boundary-specific inputs and map the same internal execution result into their response schemas.
- Existing external semantics remain unchanged: integrated not-found outcomes use top-level `not_found`, while progressive keeps top-level `ok` with `result_set.status=not_found`.
- Lazy query-candle loading preserves the established candidate-first failure priority and avoids loading reranking inputs when candidate lookup already failed or returned nothing.

- Shared-execution/API/progressive focused verification: `90 passed, 1 skipped`
- Full suite after this batch: `273 passed, 1 skipped`

The fourth Phase 5 batch validates scope earlier, centralizes shared policy mapping, and splits the service orchestrator by responsibility.

- Integrated search and progressive `/input-pattern` validate required scope after metadata, intent, and catalog resolution but before market-candle reads or image-feature extraction. Metadata interpretation remains before this check because image, prompt, filename, and catalog evidence can supply required scope values.
- [SearchRequestResolver](../../../app/application/request.py) owns metadata extraction, intent application, request validation, and market-symbol resolution.
- [QueryPreparationService](../../../app/query_preparation/preparation.py) is the façade that coordinates source resolution and feature assembly.
- [QuerySourceResolver](../../../app/query_preparation/source.py) owns DB/image query-source selection, coverage evaluation, fallback, and tail-patch source preparation. [QueryFeatureAssembler](../../../app/query_preparation/assembly.py) owns fixed-window feature construction, hybrid-tail alignment, confidence calculation, and frontend price-level projection.
- [SearchExecutionService](../../../app/similarity_search/execution.py) continues to own candidate lookup and reranking, while [SearchResponseMapper](../../../app/application/responses.py) owns external response construction.
- [search_options.py](../../../app/search_intent/options.py) uses one integrated/progressive `SearchOptions` builder and shared scope rules. [market_policy.py](../../../app/market_data/policy.py) is the single source for quote-asset and market-type priority; interval duration remains centralized in `market_data/intervals.py`.
- `AnalysisService` is now a thin flow coordinator. Source-resolution and feature-assembly behaviors are tested against their owning components, while `QueryPreparationService` retains a focused façade-coordination test. The temporary private compatibility delegates have been removed.

- Service-split/policy/API focused verification: `97 passed`
- Full suite after this batch: `275 passed, 1 skipped`

The fifth and final Phase 5 batch makes image-tail splicing continuous without rewriting authoritative DB points.

- A tail patch now requires the image point immediately before the missing tail in addition to all missing points.
- That predecessor is aligned to the last DB feature point. Missing image-point deltas from the predecessor are scaled from the image price range to the DB price range, preserving the first missing interval and the following tail motion.
- Only missing image points are appended; every DB-derived feature point remains unchanged. Flat-range inputs stay anchored at the last DB price while body, wick, and volume ratios remain intact.
- Tail-alignment and integrated-search focused verification: `61 passed`
- Full suite after Phase 5 completion: `277 passed, 1 skipped`

Current disposition: all Phase 5 findings are resolved. PostgreSQL pooling was also completed in the earlier foundation-layer follow-up.

## 11. Phase 6: API and Application Assembly

### Findings

| Risk | Problem | Impact |
| --- | --- | --- |
| High | Multipart handling buffered the full body and reread the image without limits | Large uploads could multiply memory use and hold worker resources. |
| High | The API documented JPEG/PNG but did not validate MIME, magic bytes, or maximum size | Unsupported or disguised files could reach expensive image/OCR processing. |
| High | Readiness checked only the database and did not verify configured Redis connectivity | Traffic could be routed to an instance unable to honor required idempotency. |
| Medium | A manual fallback parser used raw boundary splitting | Multipart edge cases and binary boundary-like bytes carried correctness and maintenance risk. |
| Medium | Multipart parser errors were replaced with an empty form | Malformed requests lost their actual cause and produced misleading missing-part errors. |
| Medium | Progressive routes returned raw serialized JSON without validating the response model | Newly generated or cached payloads could bypass the declared endpoint contract. |
| Medium | CORS always allowed credentials without a supported browser-to-Python route | An unnecessary browser attack surface and configuration burden remained on an internal service. |
| Low | Health/readiness lacked typed models and application version had two sources | Operational payload drift and version mismatch could go unnoticed. |

### Implemented Improvements

- Replaced raw-body buffering and manual compatibility parsing with Starlette's standard streaming multipart parser. The request stream, request JSON part, and image part have independent bounds, including when `Content-Length` is absent.
- Made PNG/JPEG magic bytes authoritative, rejected unsupported formats and explicit MIME mismatches, and retained byte, pixel, and side-length limits.
- Added real connectivity checks for every configured PostgreSQL and Redis dependency; readiness returns `503` when either is unreachable.
- Validate both newly generated and idempotency-cached progressive JSON against the endpoint response model before returning byte-stable raw JSON.
- Removed CORS middleware and configuration because browsers do not directly call this Spring-internal service. CQRS is unrelated to this boundary.
- Added typed health/readiness models and made `app.__version__` the single package/application version source.

Current disposition: all Phase 6 findings are resolved. Non-standard multipart compatibility is intentionally unsupported; standard Spring multipart requests remain supported. Phase 6 full-suite verification: `290 passed, 1 skipped`.


## 12. Cumulative Change Map

| Area | Main changes |
| --- | --- |
| API | App-scoped service retrieval, trace ID, bounded standard multipart parsing, strict JPEG/PNG validation, typed health/readiness, and no browser CORS surface |
| Schema | Strict contracts; time, range, dimension, and result-limit validation |
| Domain | Invariants, exact candidate windows, optional quote volume, shared interval/result policies |
| Core | Configuration validation, canonical hashing, concurrency, 60-second deadline |
| Clients | Reusable OpenAI connection, typed errors, response validation |
| Repositories | App-scoped PostgreSQL pool, PostgreSQL/Redis timeout, read-only mode, row limits, exact source-market identity, structural contracts, complete-window filtering, safe errors/logging |
| Services | Thin `AnalysisService` orchestration, separated request/query/execution/response components, centralized scope/options mapping, typed failures, shared client injection, and image clarification responses |
| Features | OCR/image runtime boundaries, region telemetry, no blind count fallback, and image/mask/count/normalization/quality responsibility split |
| App lifecycle | AnalysisService construction, PostgreSQL/OpenAI/Redis lifespan resource management, and complete readiness checks through the same shared connections |
| Scripts | Smoke scripts aligned with settled `top_k` contract and request format |
| Tests | Contract, provider, database, Redis readiness, OCR, candidate integrity, deterministic ranking, multipart/image validation, progressive cached-response validation, and normalization regressions |
| Documents | Synchronized API, core, pipeline, Spring progressive, operations, and refactoring records |

## 13. Cumulative Verification and Runtime Check

- Full suite: `.\.venv\Scripts\python.exe -m pytest -q`
- Result: `319 passed, 1 skipped, 1 warning`
- The warning is an existing pytest cache-directory permission warning, not a product-code failure.
- `git diff --check`: no whitespace errors; only Windows working-tree CRLF-to-LF notices.
- Modified and new Python modules compiled successfully.
- Local Uvicorn startup verified on 2026-08-24:
  - `GET /api/v1/health`: `200`, `status=ok`, with the package/application version from one source
  - `GET /api/v1/health/readiness`: `200` only when configured PostgreSQL and Redis dependencies are reachable

Automated tests made no paid OpenAI calls; provider paths use fakes/mocks. Environment-dependent checks such as real Redis multi-process testing remain opt-in.

## 14. Follow-up Disposition

### Final search-contract hardening complete

- Complete: continue through deterministic ranked feature pages until the valid `top_k * 10` candidate target is filled or exhausted after incomplete candle windows are excluded.
- Complete: convert invalid source and candidate DB candle rows into typed `RepositoryInvalidResponse` failures so expected external-data defects do not become raw HTTP 500 errors.
- Complete: remove the two `AnalysisService` private compatibility delegates, split source resolution from feature assembly, and target each owning component directly in focused tests.
- Complete: synchronize backend integration, implementation status, handoff, API, pipeline, progressive, operations, and environment-reference documents with the refactored codebase.

### Phase 4-A low-priority follow-up complete

- Complete: move identical `clamp` and linear `slope` helpers into the shared numeric module.
- Intentionally separate: min-max normalization has different empty-input contracts.

The inactive OpenAI prompt/client implementation remains out of scope while current runtime configuration uses `local_ocr` metadata and heuristic intent resolution.

### Phase 4-B image/OCR follow-up complete

- Complete: measure decode versus region cost and lazily share only expensive region/mask/count preprocessing within one decoded image.
- Complete: replace direct private-helper image-test access with explicit package APIs and a runtime injection seam.

### Phase 1-3 follow-up remediation

- Completed: source-candle reads require the resolved exchange and market type, and integrated/progressive paths preserve that identity.
- Completed: blank logical request identifiers are rejected.
- Completed: repository boundaries use structural `Protocol` contracts and PostgreSQL market-symbol/identity behavior has direct regression coverage.
- Completed: restrict `APP_ENV` to `local`, `test`, `development`, `staging`, `production`, plus three aliases, and reject unknown values at startup.
- Completed: configure a per-process PostgreSQL pool with minimum 1, maximum defaulting to `SEARCH_MAX_CONCURRENCY`, a 5-second acquisition timeout, lifespan ownership, and readiness integration.
- Keep inactive OpenAI implementation and prompt changes deferred while the active backends remain local OCR and heuristic.

## 15. Update Rules

- Keep completed Phase 6 behavior synchronized with the paired API, pipeline, and operations documents.
- Record settled policy values and reasons in Section 4.
- Record actual changes, test files, and exact verification results for the final tests/scripts/document audit.
- Never mark unexecuted work complete.
- When API, pipeline, or operations behavior changes, update existing paired authoritative documents as well as this record.
- At completion, update branch/commit state, full test results, and remaining operational work.
