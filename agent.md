# AGENT_CONTEXT

- Project name: `catchnexttrading`
- Current codebase: `analyze`
- This repository is the Python FastAPI analysis server for the Catch Next Trading service.
- Server name used in this project: `Search Engine Server`.

## Project Overview

`catchnexttrading` is a service for finding historically similar cryptocurrency chart segments.

Users send a chart image together with a natural-language request. The service interprets both the chart context in the image and the intent described by the user, then searches historical Binance candle data for past segments that showed similar movements. The goal is not to provide direct trading signals. Instead, the service helps users reference what happened afterward when a similar market structure appeared in the past.

The FastAPI analysis server handles analysis-oriented work that is better suited to Python than to the Spring Boot backend. This includes chart image processing, assistance with multimodal request interpretation, feature extraction, pattern and event detection, similarity calculation, and search result ranking.

The full system is divided into the following components.

- Spring Boot API server (`weasel-api`): user-facing REST APIs, OAuth session authentication, chat history, token/credit logic, request validation, and frontend integration.
- Spring Boot batch server (`weasel-batch`): collection of historical Binance market data, candle partition preparation, and derived candle aggregation.
- Spring Boot core module (`weasel-core`): shared domain models, repositories, and Flyway migrations for users, markets, chats, and future search metadata.
- Python FastAPI analysis server (`analyze`, called the `Search Engine Server` in this project): chart image analysis, pattern feature extraction, similarity search/ranking logic, and structured analysis result generation.
- React frontend: chat-style chart analysis workspace, image attachment, user prompt input, history exploration, and result visualization.

The analysis server should be treated as an internal service behind the Spring API, not as a public user API. User identification, authorization checks, payment/token deduction, chat persistence, and attachment ownership management are Spring backend responsibilities. The FastAPI service receives analysis requests that have already passed authentication and authorization, returns structured results, and the backend stores those results before presenting them to the user.

## FastAPI Server Development Conventions

This server is closer to an analysis pipeline than a typical CRUD backend. The purpose of these conventions is not to add features as quickly as possible, but to keep API contracts, data models, search algorithms, and external integration code from becoming tangled as the analysis logic grows.

### Core Principles

- FastAPI should focus on HTTP input/output and dependency assembly. Do not put analysis decisions, feature extraction, or similarity calculations directly inside routers.
- The Spring API owns user-facing state. FastAPI must not directly handle user sessions, authorization, payment, credit deduction, or chat persistence.
- All API responses should prioritize structured JSON over human-readable prose. Consider both frontend display and Spring persistence.
- Do not guess uncertain inputs. If values that affect analysis quality are missing, such as `symbol`, `timeframe`, or an image reference, return an explicit state such as `failed` or `needs_clarification`.
- Analysis results should be reproducible. Design the system so that random seeds, model versions, feature versions, and search options can be recorded, making the same input and data version produce the same result whenever possible.

### Recommended Directory Structure

Start small at first, but expand in the following direction as functionality grows.

```text
app/
  main.py                  # FastAPI app creation, middleware, router registration
  api/
    health.py              # Operational endpoints such as health/readiness
    analysis.py            # Internal analysis request endpoints for Spring
  schemas/
    analysis.py            # Request/response Pydantic models
    common.py              # Shared status, error, page/option models
  services/
    analysis_service.py    # Orchestrates the full analysis request flow
    ranking_service.py     # Scores and ranks candidates
  domain/
    models.py              # Internal domain models unrelated to HTTP
    enums.py               # Status, timeframe, market scope, and similar enums
  features/
    chart_image.py         # Image-based feature extraction
    candle_window.py       # Candle window feature extraction
  search/
    similarity.py          # Similarity calculation
    candidates.py          # Candidate segment lookup/filtering
  clients/
    spring.py              # Calls to internal Spring APIs when needed
    storage.py             # Image/object storage access
  repositories/
    market_data.py         # DB/read-model access when needed
  core/
    config.py              # Environment configuration
    logging.py             # Logging configuration
    errors.py              # Shared exceptions and error conversion
```

There is no need to create every folder from the beginning. However, when it is unclear where new code belongs, split HTTP request/response code into `api` and `schemas`, business flow into `services`, pure calculation into `features` or `search`, and external integrations into `clients` or `repositories`.

### Router Rules

- Keep router functions thin. They should receive input models, call service functions, and return response models.
- Place URLs under a version prefix, for example `/api/v1/analysis/search`.
- Do not design this server like a public user API. Its caller is primarily the Spring API.
- Endpoint names should express analysis work units rather than verbs. Examples: `POST /analysis/search`, `POST /analysis/extract-features`.
- Do not perform database access, filesystem access, model inference, or similarity calculation directly in routers.

### Pydantic Schema Rules

- All incoming and outgoing external data must be defined as Pydantic models.
- Separate request models from response models. Do not expose internal calculation models directly as API responses.
- Use `snake_case` field names by default to align with Spring and the frontend.
- Design responses so they can include at least `status` and `warnings`.
- Use `datetime` values that serialize to timezone-aware ISO 8601 strings for dates and times.
- Document the meaning and range of score values. Example: `0.0` to `1.0`, where larger means more similar.

### Service Layer Rules

- A service should orchestrate one use case, such as analysis request validation, image feature extraction, candidate search, ranking, and response assembly.
- Services should not depend directly on FastAPI `Request`, `Response`, or `Depends`.
- Split analysis pipeline stages into small functions whenever possible. Future model replacement or feature version changes should be easy.
- For heavy work, consider timeouts, input size limits, and traceable request IDs.

### External Dependency Rules

- Isolate access to Spring, object storage, databases, LLM/model providers, and Binance data behind `clients` or `repositories`.
- External call functions must always set timeouts.
- Convert external call failures into structured internal errors instead of exposing raw exceptions.
- User-facing data writes should go through Spring. Data written directly by FastAPI should be limited to analysis-server responsibilities such as analysis caches, feature indexes, and read models.

### Error And Status Rules

- Use clear states instead of generic exception strings.

```text
ok
needs_clarification
invalid_request
not_found
failed
```

- Distinguish missing input, image analysis failure, no candidates, and external data access failure with different states or error codes.
- Put issues that affect analysis quality into `warnings`. Examples: low image resolution, uncertain symbol, inferred timeframe.

### Configuration Rules

- Gather environment-specific values in one place, `core/config.py`.
- Do not hardcode URLs, API keys, database connection information, or model paths in code.
- `.env.example` should contain only required environment variable names and safe examples.
- Separate production defaults from local development defaults.

### Logging Rules

- Use `request_id`, `thread_id`, and `user_message_id` as log tracing keys.
- Do not log original image URLs, full user prompts, authentication tokens, or personally identifiable information.
- Log elapsed time for each analysis stage, such as image preprocessing, feature extraction, candidate search, and ranking.
- Error logs should make it clear which stage failed.

### Testing Rules

- Router tests should validate request/response contracts with FastAPI `TestClient`.
- Service tests should replace external dependencies with mocks/fakes and validate the analysis flow.
- Pure calculation functions should have unit tests with clear inputs and outputs.
- Candidate ranking and similarity calculation should have regression tests based on small fixture data.
- When adding a new API, include at least one success case and one representative failure case.

### Asynchronous Processing Rules

- Short work that can finish within an HTTP request may use synchronous responses.
- Design long-running work such as image processing, large candidate searches, and model inference so it can later be separated into job-based asynchronous processing.
- CPU-bound operations do not become faster just by adding `async def`. Consider separate workers, process pools, batch jobs, or vector indexes when needed.

### Naming Rules

- Use `snake_case` for Python files, functions, and variables.
- Use `PascalCase` for Pydantic models and classes.
- Use lowercase `snake_case` for API status strings.
- Keep feature names and ranking metric names consistent across documentation and code.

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

### Prohibited Patterns

- Do not put request validation, image processing, database access, ranking, and response assembly all into a single router function.
- Do not return analysis results only as one free-form string.
- Do not directly modify user state owned by Spring from FastAPI.
- Do not attach temporary experiment code directly to production routers.
- Do not collapse all failures into a single `500`. Return meaningful states so the Spring caller can handle follow-up behavior.

## Language Note

This document is written in English only to aid understanding. Overall collaboration and day-to-day work for this project will proceed in Korean.
