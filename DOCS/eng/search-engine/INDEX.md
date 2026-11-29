# Search Engine Documentation

Start with scope and the pipeline. Use the owning feature for policy changes, code documents for implementation structure, and integration documents for cross-project contracts.

| Document | Purpose |
| --- | --- |
| [OVERVIEW](OVERVIEW.md) | Service scope |
| [PIPELINE](PIPELINE.md) | End-to-end processing order |
| [chart_interpretation/POLICY](chart_interpretation/POLICY.md) | Image admission, metadata/OCR and shape evidence |
| [chart_interpretation/code/LOCAL_VERIFICATION](chart_interpretation/code/LOCAL_VERIFICATION.md) | Manual image and provider smoke checks |
| [search_intent/POLICY](search_intent/POLICY.md) | Supported expressions, merge rules and tier behavior |
| [search_intent/code/ADAPTERS](search_intent/code/ADAPTERS.md) | Intent provider implementation |
| [query_preparation/POLICY](query_preparation/POLICY.md) | DB/image selection, coverage, tails and display projection |
| [candle_features/POLICY](candle_features/POLICY.md) | Shared feature channels, window sizes and versions |
| [similarity_search/POLICY](similarity_search/POLICY.md) | Candidate validity, filters and reranking |
| [similarity_search/code/RETRIEVAL](similarity_search/code/RETRIEVAL.md) | Feature-table routing and PostgreSQL reads |
| [market_data/POLICY](market_data/POLICY.md) | Catalog identity and available corpus |
| [application/POLICY](application/POLICY.md) | Checkpoints, retries and accepted tier binding |
| [application/code/IDEMPOTENCY](application/code/IDEMPOTENCY.md) | Redis keys, execution tokens and crash limits |
| [application/integration/API_CONTRACT](application/integration/API_CONTRACT.md) | HTTP payloads, states and error codes |
| [application/integration/SPRING_INTEGRATION](application/integration/SPRING_INTEGRATION.md) | Cross-project ownership and handoff requirements |
| [application/integration/PROGRESSIVE_ENDPOINTS](application/integration/PROGRESSIVE_ENDPOINTS.md) | Spring staged call and checkpoint examples |
| [code/CODE_STRUCTURE](code/CODE_STRUCTURE.md) | Package map, dependencies and class responsibilities |
| [code/RUNTIME](code/RUNTIME.md) | Shared pools, SDK clients and execution wiring |
| [operations/CONFIGURATION](operations/CONFIGURATION.md) | Environment settings and runtime limits |
| [operations/SERVER_OPERATIONS](operations/SERVER_OPERATIONS.md) | Start, stop, restart and troubleshooting |
| [operations/CENTRAL_DEPLOYMENT](operations/CENTRAL_DEPLOYMENT.md) | Central deployment integration contract |
| [operations/RESPONSE_MEASUREMENTS](operations/RESPONSE_MEASUREMENTS.md) | Dated fixture response-size observations |
| [monitoring/CONFIGURATION](monitoring/CONFIGURATION.md) | Metrics/log activation and process topology |
| [monitoring/integration/MAIN_SERVER_INTEGRATION](monitoring/integration/MAIN_SERVER_INTEGRATION.md) | Collection schema and shared monitoring integration |
| [ROADMAP](ROADMAP.md) | Unfinished work and deferred scope |

## Documentation ownership

- `POLICY`: current decisions, inputs/outputs and failure semantics owned by one feature.
- `code`: package/class dependencies, adapters and implementation mechanics.
- `integration`: only fields, guarantees and actions another project must coordinate. Internal SQL, Redis layout and local benchmarks belong elsewhere.
- `operations`: settings, deployment, runbooks and dated measurements.
- Add these subfolders only when there is real content. Cross-feature concerns stay in application or shared code documents. The pipeline links policies instead of duplicating thresholds and schemas.
- English and Korean trees mirror each other. Update links and both languages when moving content. Archived designs and audit records are historical evidence, not active policy.

[Release process](../RELEASE_PROCESS.md) · [Refactoring audit record](../refactoring/FULL_CODEBASE_REFACTORING.md) · [Superseded MVP design](../refactoring/archive/MVP_DESIGN.md)

[Korean counterpart](../../ko/search-engine/INDEX_ko.md)
