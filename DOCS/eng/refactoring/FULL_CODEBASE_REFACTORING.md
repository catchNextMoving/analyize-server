# Full Codebase Refactoring Audit and Progress Record

Korean document: [전체 코드베이스 리팩터링 검수 및 진행 기록](../../ko/refactoring/FULL_CODEBASE_REFACTORING_ko.md)

## 1. Purpose and Current Status

This living document records the maintainability and code-quality audit of the entire Search Engine Server. It tracks the original review plan, findings by phase, policy decisions, implemented changes, verification evidence, and remaining work. Existing functional documents describe the current contract; this document preserves the refactoring rationale and progress that led to it.

| Item | Current value |
| --- | --- |
| Project | `catchnexttrading` / `analyze` |
| Service | Search Engine Server |
| Working branch | `refactor/search-contract-hardening` |
| Progress | Phases 1-6 complete |
| Completed | Contract/domain, provider, repository/concurrency foundations, candidate/ranking correctness, image/OCR failure boundaries, service-layer restructuring, and API/application assembly hardening |
| Next | Complete the final tests, scripts, and paired-document consistency audit |
| Latest full verification | `290 passed, 1 skipped` |
| Last updated | 2026-08-24 |

Phase 4-A, 4-B, and the first Phase 5 lifecycle batch are recorded in local commits `7165cc8`, `e9fd1ff`, and `79fa2d7`. The unknown candle-count failure contract is kept in its own cohesive local commit. Nothing has been pushed.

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

The order follows data from the external boundary through foundation and orchestration layers into search algorithms. Later quality decisions are trustworthy only after earlier contracts and invariants are stable.

| Phase | Scope | Why this order | Status |
| --- | --- | --- | --- |
| 1 | `app/api`, `app/schemas`, external contracts, domain input invariants | Stop invalid input and contract drift before auditing internal behavior | Complete |
| 2 | `app/core`, `app/clients`, `app/repositories`, configuration and external I/O | Establish shared timeout, error, and connection policies | Complete |
| 3 | Repositories, concurrency, PostgreSQL/Redis boundaries, and idempotency | Stabilize persistence and execution ownership before analysis decisions | Complete |
| 4-A | General features, candidate lookup, similarity, and reranking | Verify data integrity, scoring correctness, and deterministic ordering | Correctness complete; optional helper deduplication remains |
| 4-B | Image input, OCR, chart region, and candle-shape extraction | Define quality gates and maintainable preprocessing boundaries | Correctness and failure contracts complete; measurement/test-coupling follow-up remains |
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
| Medium | Candle/window/candidate domain construction had weak invariants | Invalid state failed late in search/ranking |
| Low | External and internal objects were both named `CandidateListing` | Import and ownership ambiguity |

### Implemented Improvements

- Added a shared strict `ContractModel` with `extra="forbid"` and `allow_inf_nan=False`.
- Restricted `top_k` to `10/20/30`, preserving the default of 20.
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

Primary code: [analysis.py](../../../app/schemas/analysis.py), [models.py](../../../app/domain/models.py), [canonical.py](../../../app/core/canonical.py), [search_intent.py](../../../app/features/search_intent.py)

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
| Medium | Backend names, timeout relationships, timezone, and other settings lacked startup validation | Bad deployment configuration failed only on a request |
| Medium | API keys and database/Redis passwords could appear in settings repr | Secret exposure in logs or debugging output |
| Medium | Production/local database fallback boundaries were unclear | Cross-environment data source mistakes |
| Medium | Redis and PostgreSQL did not know the overall remaining search budget | Child I/O could continue beyond the parent request budget |
| Low | Interval-duration mappings were duplicated | Paths could drift when intervals changed |

### Implemented Improvements

- Added startup validation in `Settings.__post_init__` for backends, prefixes, timezone, timeouts, ratios, TTLs, and resource limits.
- Required OpenAI timeouts below the 60-second overall budget and idempotency in-progress TTLs of at least 60 seconds.
- Marked secret fields `repr=False`, normalized empty strings, and separated local/production database environment precedence.
- Added typed provider/repository timeout, unavailable, invalid-response, and result-limit errors in [external_io.py](../../../app/external_io.py).
- Added a reusable app-scoped [OpenAIClient](../../../app/clients/openai_client.py) managed by application lifespan.
- Converted missing output, invalid JSON, and non-object OpenAI payloads to `ProviderInvalidResponse`.
- Opened PostgreSQL connections read-only and bounded connection/query timeouts by the remaining request budget.
- Translated driver failures to `RepositoryTimeout` or `RepositoryUnavailable`.
- Limited source candle reads to `DATABASE_MAX_SOURCE_CANDLES + 1` and explicitly failed above the default limit of 3000.
- Checked the remaining budget before Redis commands and added structured idempotency failure logs.
- Consolidated interval lengths in [intervals.py](../../../app/domain/intervals.py).

Primary code: [config.py](../../../app/core/config.py), [openai_client.py](../../../app/clients/openai_client.py), [postgres.py](../../../app/repositories/postgres.py), [redis.py](../../../app/repositories/redis.py), [market_data.py](../../../app/repositories/market_data.py)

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

Primary code: [concurrency.py](../../../app/core/concurrency.py), [deadline.py](../../../app/core/deadline.py), [main.py](../../../app/main.py), [analysis.py](../../../app/api/analysis.py), [analysis_service.py](../../../app/services/analysis_service.py)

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

- Centralized the policy in [shape_quality.py](../../../app/features/shape_quality.py).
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
| [chart_shape.py](../../../app/features/chart_shape.py) | Safe runtime boundary, image decode, strategy order, window selection, quality calculation, public API | 263 lines |
| [candle_detection.py](../../../app/features/candle_detection.py) | Shared color preparation, mask sufficiency, monochrome foreground | ~109 lines |
| [image_candle_count.py](../../../app/features/image_candle_count.py) | Colored, monochrome, x-profile, periodic counts and visible x-range | ~366 lines |
| [shape_sampling.py](../../../app/features/shape_sampling.py) | Binned sampling, point models, buckets, outliers, interpolation, normalization | ~582 lines |
| [shape_fallbacks.py](../../../app/features/shape_fallbacks.py) | Legacy colored and monochrome fallback strategies | ~345 lines |
| [candle_masks.py](../../../app/features/candle_masks.py) | Color candidates, polarity, component/overlay cleanup, explicit package API | ~422 lines |
| [candle_count.py](../../../app/features/candle_count.py) | Merge pixel, badge, and temporal count evidence | ~101 lines |
| [shape_normalization.py](../../../app/features/shape_normalization.py) | Feature-point interpolation and the shared image price curve | ~110 lines |
| [shape_quality.py](../../../app/features/shape_quality.py) | Quality threshold, region telemetry, usability, and user message | 42 lines |

- Removed re-export of more than 20 mask-private helpers from `chart_shape.py` and added a small explicit package API to `candle_masks.py`.
- Updated OCR and unit tests to depend on the module that owns each behavior instead of facade-private implementation details.
- Changed shape-point interpolation to linear neighbor traversal, matching feature-point interpolation.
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

Remaining Phase 4-A work is limited to optional low-priority helper deduplication where semantics are genuinely identical. OpenAI intent wording is explicitly deferred while the active backends remain `local_ocr` and heuristic.

## 10. Phase 5 Service-Layer Audit and Implementation

The previous-session service-layer audit produced the following findings. The current disposition was rechecked against the repository on 2026-08-24 rather than copied from conversation history.

| Priority | Finding at audit time | Current disposition |
| --- | --- | --- |
| High | API routes rebuilt the full service/repository/provider graph through `create_analysis_service()` per request | Resolved. `create_app()` builds one app-scoped service and routes retrieve it from `app.state`. |
| High | Progressive `/results` swallowed DB query-candle reload failures as an empty list | Resolved. `RepositoryError` becomes `status=failed` with `market_data_lookup_failed`. |
| High | Expected metadata-provider, market-symbol repository, and ranking failures had inconsistent domain/HTTP outcomes | Resolved. Typed expected failures map to `metadata_extraction_failed`, `market_symbol_lookup_failed`, or `ranking_failed`; unexpected programming defects still propagate. |
| High | Integrated and progressive flows duplicated candidate lookup, empty-result handling, error mapping, and reranking | Resolved. Both use `SearchExecutionService`. |
| Medium | Required-scope checks happened after DB/image query preparation | Resolved. Scope is checked before market-candle reads and image-feature extraction. Metadata/OCR interpretation remains first by design because image, prompt, filename, and catalog evidence can supply the required scope. |
| Medium | Backend and provider configuration errors appeared on the first request | Resolved. `Settings` and app-scoped service construction validate active configuration during application creation. |
| Medium | Image-tail patching accepted enough points without enforcing shape quality | Resolved. Extraction warnings are preserved and unusable low-quality tail results are rejected. |
| Medium | Global DB/image min-max mapping did not guarantee continuity at the tail splice | Resolved. The missing-tail predecessor is joined to the last DB point and only scaled relative tail movement is appended. |
| Medium | Quote/market priority, interval duration, and option mapping policies were duplicated | Resolved. They are centralized in `market_policy.py`, `intervals.py`, and `search_options.py`. |
| Low | `_backend_warnings()` declared `list[str]` although it returned `list[WarningMessage]`; relevant helpers lacked types | Resolved for the identified mismatch and newly extracted service seams. `_backend_warnings()` and tail-alignment inputs/results now use their actual types. |
| Low | `AnalysisService` owned nine dependencies plus request interpretation, source selection, fallback, search, and response mapping | Resolved by responsibility. Request resolution, query preparation, common execution, option policy, and response mapping are separate components; `AnalysisService` remains the thin coordinator with two temporary compatibility delegates. |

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
- [SearchRequestResolver](../../../app/services/search_request_resolver.py) owns metadata extraction, intent application, request validation, and market-symbol resolution.
- [QueryPreparationService](../../../app/services/query_preparation.py) owns DB/image query-source selection, coverage evaluation, fallback, and tail-patch preparation.
- [SearchExecutionService](../../../app/services/search_execution.py) continues to own candidate lookup and reranking, while [SearchResponseMapper](../../../app/services/search_response_mapper.py) owns external response construction.
- [search_options.py](../../../app/services/search_options.py) uses one integrated/progressive `SearchOptions` builder and shared scope rules. [market_policy.py](../../../app/domain/market_policy.py) is the single source for quote-asset and market-type priority; interval duration remains centralized in `domain/intervals.py`.
- `AnalysisService` is now a thin flow coordinator. Two private compatibility delegates remain temporarily for tests that directly exercise image fallback/tail preparation.

- Service-split/policy/API focused verification: `97 passed`
- Full suite after this batch: `275 passed, 1 skipped`

The fifth and final Phase 5 batch makes image-tail splicing continuous without rewriting authoritative DB points.

- A tail patch now requires the image point immediately before the missing tail in addition to all missing points.
- That predecessor is aligned to the last DB feature point. Missing image-point deltas from the predecessor are scaled from the image price range to the DB price range, preserving the first missing interval and the following tail motion.
- Only missing image points are appended; every DB-derived feature point remains unchanged. Flat-range inputs stay anchored at the last DB price while body, wick, and volume ratios remain intact.
- Tail-alignment and integrated-search focused verification: `61 passed`
- Full suite after Phase 5 completion: `277 passed, 1 skipped`


## 11. Cumulative Change Map

| Area | Main changes |
| --- | --- |
| API | App-scoped service retrieval, trace ID, bounded standard multipart parsing, strict JPEG/PNG validation, typed health/readiness, and no browser CORS surface |
| Schema | Strict contracts; time, range, dimension, and result-limit validation |
| Domain | Invariants, exact candidate windows, optional quote volume, shared interval/result policies |
| Core | Configuration validation, canonical hashing, concurrency, 60-second deadline |
| Clients | Reusable OpenAI connection, typed errors, response validation |
| Repositories | PostgreSQL/Redis timeout, read-only mode, row limits, complete-window filtering, safe errors/logging |
| Services | Thin `AnalysisService` orchestration, separated request/query/execution/response components, centralized scope/options mapping, typed failures, shared client injection, and image clarification responses |
| Features | OCR/image runtime boundaries, region telemetry, no blind count fallback, and image/mask/count/normalization/quality responsibility split |
| App lifecycle | AnalysisService construction, OpenAI/Redis lifespan resource management, and dependency-complete readiness checks |
| Scripts | Smoke scripts aligned with settled `top_k` contract and request format |
| Tests | Contract, provider, database, Redis readiness, OCR, candidate integrity, deterministic ranking, multipart/image validation, progressive cached-response validation, and normalization regressions |
| Documents | Synchronized API, core, pipeline, Spring progressive, operations, and refactoring records |

## 12. Cumulative Verification and Runtime Check

- Full suite: `.\.venv\Scripts\python.exe -m pytest -q`
- Result: `290 passed, 1 skipped, 1 warning`
- The warning is an existing pytest cache-directory permission warning, not a product-code failure.
- `git diff --check`: no whitespace errors; only Windows working-tree CRLF-to-LF notices.
- Modified and new Python modules compiled successfully.
- Local Uvicorn startup verified on 2026-08-24:
  - `GET /api/v1/health`: `200`, `status=ok`, with the package/application version from one source
  - `GET /api/v1/health/readiness`: `200` only when configured PostgreSQL and Redis dependencies are reachable

Automated tests made no paid OpenAI calls; provider paths use fakes/mocks. Environment-dependent checks such as real Redis multi-process testing remain opt-in.

## 13. Remaining Work

### Phase 4-A low-priority follow-up

- Deduplicate normalize, clamp, and slope helpers only where their edge-case semantics are demonstrably identical.

The inactive OpenAI prompt/client implementation remains out of scope while current runtime configuration uses `local_ocr` metadata and heuristic intent resolution.

### Phase 4-B image/OCR follow-up

- Measure and, if justified, share decoded image/region/count preprocessing within one request.
- Reduce private-helper test coupling opportunistically as public seams are introduced.

### Phase 6 API and application assembly

The Phase 6 implementation is complete. The original findings were resolved as follows:

| Priority | Finding at audit time | Current disposition |
| --- | --- | --- |
| High | Multipart handling buffered the full body and reread the image without limits | Resolved. Requests are streamed through Starlette's standard multipart parser, the actual body is bounded even without `Content-Length`, and request/image parts are read in bounded chunks with independent limits. |
| High | The API documented JPEG/PNG but did not validate MIME, magic bytes, or maximum size | Resolved. PNG/JPEG magic bytes are authoritative, unsupported formats are rejected, explicit MIME mismatches fail, and byte/pixel/side limits remain enforced. |
| High | Readiness checked only the DB and could report ready with invalid PostgreSQL/Redis configuration | Resolved. Readiness performs real connectivity checks for every configured PostgreSQL and Redis dependency and returns `503` when either is unavailable. |
| Medium | The manual fallback parser used `body.split(boundary)` and carried RFC edge-case risk | Resolved. The raw compatibility parser and boundary scanning were removed; only the standard parser path remains. |
| Medium | Every `request.form()` exception became an empty form, losing malformed-multipart cause | Resolved. Parser failures are preserved as structured malformed-multipart errors; there is no permissive raw fallback. |
| Medium | Progressive routes serialized Pydantic models to raw `Response`, bypassing response validation | Resolved. Newly generated and idempotency-cached JSON are both validated against the endpoint response model before raw bytes are returned, preserving byte-stable cached responses. |
| Medium | Unknown fields were ignored and excluded from idempotency hashes | Resolved. All external contract models use `extra="forbid"`, so unknown fields are rejected before canonical hashing. |
| Medium | CORS always allowed credentials without validating origin combinations | Resolved by removing CORS entirely. This server is Spring-internal and has no supported browser-to-Python route. CQRS is unrelated to this deployment boundary. |
| Low | Readiness lacked a response model and the app version duplicated `pyproject.toml` | Resolved. Health/readiness use typed response models and `app.__version__` is the single application/package version source used by setuptools and FastAPI. |

The implementation intentionally does not preserve the non-standard multipart compatibility path. Standard Spring multipart requests remain supported through the framework parser. Contract, parser, image-format, readiness, CORS, and progressive cached-response regressions are covered by the full suite (`290 passed, 1 skipped`).

## 14. Update Rules

- Keep completed Phase 6 behavior synchronized with the paired API, pipeline, and operations documents.
- Record settled policy values and reasons in Section 4.
- Record actual changes, test files, and exact verification results for the final tests/scripts/document audit.
- Never mark unexecuted work complete.
- When API, pipeline, or operations behavior changes, update existing paired authoritative documents as well as this record.
- At completion, update branch/commit state, full test results, and remaining operational work.
