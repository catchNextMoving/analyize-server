# Backend Integration Notes

## Purpose
This document records the minimum backend context the FastAPI analysis server should know while the chart search feature is being designed.

## Service Boundary
The FastAPI server should focus on analysis and search computation. It should not own user sessions, billing, credit debit, chat history, or attachment authorization.

Spring API owns:

- OAuth session authentication
- user and credit domain
- chat thread/message/attachment persistence
- uploaded image storage metadata
- request ownership checks
- final API responses to the frontend

FastAPI owns:

- image preprocessing and chart-region analysis
- extraction of chart/pattern features
- conversion of interpreted intent into search parameters when needed
- candidate scoring and ranking
- structured analysis output for Spring to persist

## Expected Request Shape
The Spring API should call FastAPI with a backend-internal request after user input has been accepted.

The request should include:

```text
request_id
thread_id
user_message_id
image reference or readable internal URL
prompt text
confirmed symbol when available
confirmed timeframe when available
confirmed market_scope when available
interpreted intent JSON when available
search limits/options
```

FastAPI should treat missing or uncertain required metadata as a structured error or clarification requirement, not as a generic failure.

## Expected Response Shape
FastAPI should return structured data, not only prose.

Useful response fields:

```text
status
detected_metadata
interpreted_intent
query_features
candidate_results
ranking_explanation
warnings
```

Candidate results should identify historical windows by market symbol/listing, timeframe, window start/end time, similarity score, and after-window outcome metrics when available.

## Data Access Direction
For MVP, prefer Spring-orchestrated calls where possible. If FastAPI needs direct database access later for high-volume similarity search, keep it read-only for market/search feature data and avoid writing user-facing state directly.

User-facing state should flow back through Spring so chat history, credit ledger, and search request/result state stay consistent.

