# AGENT_CONTEXT

- Project name: `catchnexttrading`
- Current codebase: `analyze`
- This repository is the Python FastAPI analysis server for the Catch Next Trading service.
- Server name used in this project: `Search Engine Server`.

## Project Overview
`catchnexttrading` is a historical crypto chart similarity search service.

Users submit a chart image together with a natural-language request. The service interprets the visual chart context and the user's written intent, then searches historical Binance candle data for past chart sections that behaved similarly. The goal is not to provide direct trading signals. The goal is to show historical analogues and what happened after similar market structures appeared.

The FastAPI analysis server is responsible for analysis-heavy and ML-friendly work that is better handled in Python than in the Spring Boot backend. This includes chart image processing, multimodal request interpretation support, feature extraction, pattern/event detection, similarity scoring, and search result ranking.

The broader system is split across these components:

- Spring Boot API server (`weasel-api`): user-facing REST APIs, OAuth session auth, chat history, token/credit logic, request validation, and frontend integration.
- Spring Boot batch server (`weasel-batch`): Binance historical market data ingestion, candle partition preparation, and derived candle aggregation.
- Spring Boot core module (`weasel-core`): shared domain models, repositories, and Flyway migrations for user, market, chat, and future search metadata.
- Python FastAPI analysis server (`analyze`, called the `Search Engine Server` in this project): chart image analysis, pattern feature extraction, similarity search/ranking logic, and structured analysis output.
- React frontend: chat-style chart analysis workspace, image attachment, user prompt entry, history navigation, and result visualization.

The analysis server should be treated as an internal service behind the Spring API, not as the public user-facing API. User identity, authorization, billing/token debit, chat persistence, and attachment ownership belong to the Spring backend. The FastAPI service should receive already-authorized analysis requests and return structured results that the backend can persist and present to the user.

## FastAPI Server Conventions

This server is closer to an analysis pipeline than a generic CRUD backend. The goal of these conventions is to keep API contracts, data models, search logic, analysis code, and external integrations separate as the project grows.

### Core Principles

- FastAPI should focus on HTTP I/O and dependency wiring. Analysis decisions, feature extraction, and similarity scoring should not live directly inside route handlers.
- Spring API owns user-facing state. FastAPI should not manage user sessions, authorization, billing, credit debit, or chat persistence.
- API responses should prefer structured JSON over prose-only explanations.
- Uncertain inputs should not be guessed silently. Missing values such as symbol, timeframe, or image reference should produce explicit states like `failed` or `needs_clarification`.
- Analysis should be reproducible when possible. Track model versions, feature versions, search options, and relevant metadata when they affect results.

### Recommended Directory Structure

Start small, but grow toward this structure as features are added.

```text
app/
  main.py                  # FastAPI app creation, middleware, router registration
  api/
    health.py              # health/readiness endpoints
    analysis.py            # Spring-internal analysis endpoints
  schemas/
    analysis.py            # request/response Pydantic models
    common.py              # shared status, error, option models
  services/
    analysis_service.py    # orchestration for analysis requests
    ranking_service.py     # candidate scoring and ranking
  domain/
    models.py              # HTTP-independent domain models
    enums.py               # status, timeframe, market scope, etc.
  features/
    chart_image.py         # image-based feature extraction
    candle_window.py       # candle-window feature extraction
  search/
    similarity.py          # similarity scoring
    candidates.py          # candidate lookup/filtering
  clients/
    spring.py              # Spring-internal API calls when needed
    storage.py             # image/object storage access
  repositories/
    market_data.py         # DB/read-model access when needed
  core/
    config.py              # environment settings
    logging.py             # logging setup
    errors.py              # shared exceptions and error mapping
```

Do not create every folder upfront. When adding code, keep HTTP request/response concerns in `api` and `schemas`, use-case orchestration in `services`, pure computation in `features` or `search`, and external integration in `clients` or `repositories`.

### Router Rules

- Keep route handlers thin: receive a request model, call a service, return a response model.
- Put endpoints under a version prefix, such as `/api/v1/analysis/search`.
- Design endpoints for Spring API as the caller, not for direct public user access.
- Name endpoints by analysis task. Examples: `POST /analysis/search`, `POST /analysis/extract-features`.
- Do not perform database access, filesystem access, model inference, or similarity scoring directly in route handlers.

### Pydantic Schema Rules

- Define all inbound and outbound API data with Pydantic models.
- Separate request models from response models.
- Use `snake_case` field names by default to match Python and backend contracts.
- Design responses so they can include at least `status` and `warnings`.
- Use timezone-aware `datetime` values for timestamps.
- Document score ranges. For example, `0.0` to `1.0`, where higher means more similar.

### Service Layer Rules

- A service should orchestrate one use case, such as validation, image feature extraction, candidate search, ranking, and response assembly.
- Services should not depend directly on FastAPI `Request`, `Response`, or `Depends`.
- Keep pipeline steps small so models, feature versions, and ranking strategies can be replaced later.
- For heavy work, consider timeout, input-size limits, and traceable request IDs from the beginning.

### External Dependency Rules

- Isolate Spring, object storage, database, model provider, and market-data access under `clients` or `repositories`.
- Every external call should have a timeout.
- Convert external failures into structured internal errors instead of exposing raw exceptions.
- User-facing writes should flow through Spring. FastAPI-owned writes should be limited to analysis cache, feature indexes, or read models.

### Error And Status Rules

- Prefer explicit states over generic exception messages.

```text
ok
needs_clarification
invalid_request
not_found
failed
```

- Distinguish missing input, image-analysis failure, empty candidate result, and external-data failure.
- Put analysis-quality concerns in `warnings`, such as low image resolution, uncertain symbol, or inferred timeframe.

### Configuration Rules

- Keep environment-specific values in `core/config.py`.
- Do not hardcode URLs, API keys, database credentials, or model paths.
- Keep `.env.example` limited to variable names and safe examples.
- Separate local defaults from production defaults.

### Logging Rules

- Use `request_id`, `thread_id`, and `user_message_id` as trace keys.
- Do not log raw image URLs, full user prompts, auth tokens, or personally identifiable information.
- Log elapsed time per analysis stage: preprocessing, feature extraction, candidate search, and ranking.
- Error logs should clearly show which stage failed.

### Testing Rules

- Use FastAPI `TestClient` for API contract tests.
- Use mocks or fakes for external dependencies in service tests.
- Unit-test pure computation with clear input/output examples.
- Keep small fixture datasets for similarity and ranking regression tests.
- New APIs should include at least one success case and one representative failure case.

### Async Rules

- Short work that can finish inside the HTTP request may return synchronously.
- Long-running work such as image processing, large candidate search, or model inference should be designed so it can later move to a job-based flow.
- CPU-bound work does not become faster just because it is inside `async def`; consider workers, process pools, batch jobs, or vector indexes when needed.

### Naming Rules

- Use `snake_case` for Python files, functions, and variables.
- Use `PascalCase` for Pydantic models and classes.
- Use lowercase `snake_case` strings for API status values.
- Keep feature names and ranking metric names consistent between documentation and code.

### Documentation Rules

- When adding or materially updating project documentation, keep English and Korean versions together.
- Use `DOCS/eng/...` and `DOCS/ko/...` as paired documentation locations. Korean files should use the `_ko` suffix when the surrounding documents follow that convention.
- When documentation grows large or covers a separable domain, split it into a dedicated package or subdirectory, such as `DOCS/eng/search-engine/` and `DOCS/ko/search-engine/`, instead of crowding unrelated topics into one document.
- Keep paired documents aligned in structure, headings, and intent, even when the wording is not a literal translation.

### Branch And Pull Request Workflow

- Do not make implementation or documentation changes directly on `main` unless the user explicitly requests an exception.
- Before starting a change, update `main`, confirm the worktree is safe, and create a purpose-specific branch.
- Use a conventional branch prefix that matches the change: `feature/`, `fix/`, `perf/`, `refactor/`, `docs/`, `test/`, `chore/`, `build/`, or `hotfix/`.
- Write the branch suffix in lowercase kebab-case. Example: `feature/parallel-search-requests`.
- Do not use the `codex/` branch prefix unless the user explicitly requests it.
- Keep one branch focused on one reviewable purpose. Split unrelated work into separate branches or commits.
- After implementation, run proportionate tests, commit according to the commit rules below, push the branch, and open a pull request targeting `main`.
- Merge changes into `main` through the pull request after required checks and review. Do not push implementation commits directly to `main`.
- After the pull request is merged, switch back to `main`, update it from the remote, and delete the merged local and remote task branches.

### Commit Rules

- Commit subjects must start with an English conventional-style prefix such as `feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`, or `build:`.
- The subject text after the prefix must be written in Korean.
- Example: `feat: 검색엔진 MVP 기반 추가`.
- Split commits when unrelated changes can be reviewed more clearly as separate units.
- When one commit needs extra context, use multiple `-m` arguments so the subject stays concise and the body carries the details.
- Choose the appropriate commit shape case by case: one focused commit, several smaller commits, or one commit with a Korean body.

### Patterns To Avoid

- Do not place request validation, image processing, DB access, ranking, and response assembly inside one route handler.
- Do not return analysis results as a single free-form string only.
- Do not let FastAPI directly mutate user state owned by Spring.
- Do not attach experimental code directly to production routes.
- Do not collapse every failure into a generic `500`; Spring needs meaningful states for follow-up handling.
