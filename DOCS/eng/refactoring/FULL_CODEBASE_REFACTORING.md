# Full Codebase Refactoring Audit and Progress Record

Korean document: [전체 코드베이스 리팩터링 검수 및 진행 기록](../../ko/refactoring/FULL_CODEBASE_REFACTORING_ko.md)

## 1. Purpose and Current Status

This living document records the maintainability and code-quality audit of the entire Search Engine Server. It tracks the original review plan, findings by phase, policy decisions, implemented changes, verification evidence, and remaining work. Existing functional documents describe the current contract; this document preserves the refactoring rationale and progress that led to it.

| Item | Current value |
| --- | --- |
| Project | `catchnexttrading` / `analyze` |
| Service | Search Engine Server |
| Working branch | `refactor/search-contract-hardening` |
| Progress | 4 of 6 phases complete |
| Completed | API contract, foundation layers, execution orchestration, image/OCR/shape extraction |
| Next | Candidate search, similarity, and ranking quality audit |
| Latest full verification | `243 passed, 1 skipped` |
| Last updated | 2026-08-24 |

The changes are in the local working tree and have not been committed or pushed.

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
| 3 | `app/services`, concurrency, request lifetime, progressive/idempotency integration | Apply foundation policies consistently across the full request flow | Complete |
| 4 | Image input, OCR, chart region and candle-shape extraction | Define failure rules for expensive preprocessing that directly affects quality | Complete |
| 5 | `app/search`, candidate lookup, similarity, reranking | Audit algorithm correctness, performance, and determinism after boundaries stabilize | Pending |
| 6 | Integration, operations, documents, dead code, residual quality | Integrate all phases and remove remaining pre-release risk | Pending |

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

- Added startup validation in `Settings.__post_init__` for backends, CORS, prefixes, timezone, timeouts, ratios, TTLs, and resource limits.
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

- Validate `Content-Length` before reading multipart data and validate actual body size afterward.
- Limit the image part to 8 MiB with 1 MiB of multipart overhead.
- Read PNG/JPEG dimensions before decode and reject more than 12,000,000 pixels or 4096px on either side.
- Return `413` with `MULTIPART_BODY_TOO_LARGE`, `IMAGE_TOO_LARGE`, or `IMAGE_DIMENSIONS_TOO_LARGE`.
- Keep the defensive internal check even though frontend and Spring share the same 8 MiB policy.

#### Low-Quality Search Stop

- Centralized the policy in [shape_quality.py](../../../app/features/shape_quality.py).
- `quality_score < 0.35` or a missing chart region makes the result unusable.
- Full image fallback stops before candidate search and returns `needs_clarification`, `missing_fields=["image"]`, `low_image_quality`, and `이미지 품질이 저조합니다. 다른 이미지를 선택해 주세요.`
- Low-quality tail patches are skipped while usable database input is preserved.

#### OCR Confidence and Resource Lifetime

- Below-threshold local OCR no longer confirms OCR-only symbol, interval, date range, asset/instrument/product, or candle count.
- Structured metadata explicitly supplied by Spring is preserved; hybrid mode may invoke OpenAI for remaining fields.
- Reuse a lazy singleton RapidOCR engine with separate initialization and inference locks.
- Bound inference-lock waiting by the overall remaining search budget.
- Translate dependency and execution failures to `OcrRuntimeError` and expose only safe fixed warning text.
- Write debug crops into request-unique `ocr-{uuid}` directories and verify write success.

#### Responsibility Split and Calculation Consistency

The first split still left roughly 1194 lines and several responsibilities, so a structural follow-up was completed on 2026-08-24. `chart_shape.py` is now a 218-line public facade and orchestration module, down from roughly 1715 lines.

| Module | Responsibility | Size |
| --- | --- | --- |
| [chart_shape.py](../../../app/features/chart_shape.py) | Image decode, strategy order, window selection, quality calculation, public API | ~218 lines |
| [candle_detection.py](../../../app/features/candle_detection.py) | Shared color preparation, mask sufficiency, monochrome foreground | ~109 lines |
| [image_candle_count.py](../../../app/features/image_candle_count.py) | Colored, monochrome, x-profile, periodic counts and visible x-range | ~366 lines |
| [shape_sampling.py](../../../app/features/shape_sampling.py) | Binned sampling, point models, buckets, outliers, interpolation, normalization | ~582 lines |
| [shape_fallbacks.py](../../../app/features/shape_fallbacks.py) | Legacy colored and monochrome fallback strategies | ~345 lines |
| [candle_masks.py](../../../app/features/candle_masks.py) | Color candidates, polarity, component/overlay cleanup, explicit package API | ~422 lines |
| [candle_count.py](../../../app/features/candle_count.py) | Merge pixel, badge, and temporal count evidence | ~101 lines |
| [shape_normalization.py](../../../app/features/shape_normalization.py) | Feature-point interpolation and the shared image price curve | ~110 lines |
| [shape_quality.py](../../../app/features/shape_quality.py) | Quality threshold, usability, and user message | ~32 lines |

- Removed re-export of more than 20 mask-private helpers from `chart_shape.py` and added a small explicit package API to `candle_masks.py`.
- Updated OCR and unit tests to depend on the module that owns each behavior instead of facade-private implementation details.
- Changed shape-point interpolation to linear neighbor traversal, matching feature-point interpolation.
- Unified colored, monochrome, and fallback paths on the same image price curve.
- Extracted bucket decisions into helpers; no new-module function retains estimated branch complexity of 15 or higher.
- Removed duplicate candle-count and interval-duration implementations.

Verification covers encoded/pixel/side limits and 413 codes, quality 0.34 rejection and 0.35 acceptance, tail-source preservation, low-confidence OCR behavior, engine reuse/error translation, unique debug paths, and normalization equivalence.

- Structural follow-up focused tests: `25 passed`
- Phase 4 cumulative full suite: `243 passed, 1 skipped`

Tests: [test_image_input.py](../../../tests/test_image_input.py), [test_shape_quality.py](../../../tests/test_shape_quality.py), [test_shape_normalization.py](../../../tests/test_shape_normalization.py), [test_ocr_runtime.py](../../../tests/test_ocr_runtime.py), [test_chart_metadata_ocr.py](../../../tests/test_chart_metadata_ocr.py), [test_analysis_search.py](../../../tests/test_analysis_search.py)

## 9. Cumulative Change Map

| Area | Main changes |
| --- | --- |
| API | App-scoped service, trace ID, multipart/image limits |
| Schema | Strict contracts; time, range, dimension, and result-limit validation |
| Domain | Invariants, listing-name separation, shared interval/result policies |
| Core | Configuration validation, canonical hashing, concurrency, 60-second deadline |
| Clients | Reusable OpenAI connection, typed errors, response validation |
| Repositories | PostgreSQL/Redis timeout, read-only mode, row limits, safe errors/logging |
| Services | Typed failures, shared client injection, low-quality image stop |
| Features | OCR runtime and image/mask/count/normalization/quality responsibility split |
| App lifecycle | OpenAI/Redis lifespan resource management |
| Scripts | Smoke scripts aligned with settled `top_k` contract and request format |
| Tests | Contract, provider, database, OCR, image-limit/quality, normalization regressions |
| Documents | Synchronized API, core, pipeline, Spring progressive, and operations docs |

## 10. Cumulative Verification and Runtime Check

- Full suite: `.\.venv\Scripts\python.exe -m pytest -q`
- Result: `243 passed, 1 skipped, 1 warning`
- The warning is an existing pytest cache-directory permission warning, not a product-code failure.
- `git diff --check`: no whitespace errors; only Windows working-tree CRLF-to-LF notices.
- Modified and new Python modules compiled successfully.
- Local Uvicorn startup verified on 2026-08-24:
  - `GET /api/v1/health`: `200`, `status=ok`
  - `GET /api/v1/health/readiness`: `200`, `database=ok`

Automated tests made no paid OpenAI calls; provider paths use fakes/mocks. Environment-dependent checks such as real Redis multi-process testing remain opt-in.

## 11. Remaining Phases

### Phase 5: Candidate Search, Similarity, and Ranking

Not yet implemented.

1. Audit `app/search`, candidate repository queries, similarity, and reranking paths.
2. Check score ranges/direction, tie handling, determinism, and candidate deduplication.
3. Verify every path uses `top_k * 10` candidates and returns no more than `top_k` results.
4. Check vector dimension/feature-version mismatches, empty candidates, non-finite scores, and partial metadata.
5. Review repeated calculations, N+1 queries, large list copies, and sorting cost.
6. Report findings by risk, discuss only required policy decisions, then implement and regress.

### Phase 6: Integration and Final Quality Audit

Not yet implemented.

- Integrated/progressive endpoint equivalence and compatibility
- Idempotency, cancellation, timeout, readiness, and shutdown combinations
- Missing observability stages and sensitive-data logging
- Dead helpers, unused imports, duplicate constants, and obsolete compatibility branches
- Operational response-size measurements on representative production data
- Final English/Korean document and `.env.example` reconciliation
- Full suite, `git diff --check`, and manual final-diff review

## 12. Update Rules

- Add Phase 5 and 6 findings and recommendations before implementation begins.
- Record settled policy values and reasons in Section 4.
- After implementation, add actual changes, test files, and exact verification results to the phase.
- Never mark unexecuted work complete.
- When API, pipeline, or operations behavior changes, update existing paired authoritative documents as well as this record.
- At completion, update branch/commit state, full test results, and remaining operational work.
