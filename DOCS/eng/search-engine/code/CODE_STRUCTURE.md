# Search Engine Code Structure

This document describes how the code is organized, which modules own models and responsibilities, and where changes belong. The [pipeline](../PIPELINE.md) describes runtime processing; [local verification](../chart_interpretation/code/LOCAL_VERIFICATION.md) describes developer checks.

Korean document: [코드 구조](../../../ko/search-engine/code/CODE_STRUCTURE_ko.md)

## Package Layout

```text
app/
  api/
  application/
    progressive/
    bootstrap.py
  chart_interpretation/
    image/
    metadata/
    shape/
    adapters/
  search_intent/
    adapters/
  query_preparation/
  similarity_search/
    adapters/
  market_data/
    adapters/
  candle_features/
  contracts/
  adapters/
  core/
  shared/
  main.py
tests/
scripts/
```

## Functional Modules and Dependencies

`candle_features` encodes each candle's price level, body and two wicks as numbers. For example, a 24-candle window has 96 values. Search queries and historical candidates share this encoding. For each request, `query_preparation` selects DB candles, image data or a combination of both and assembles a `PreparedQuery` with the encoded search vector and display price levels.

The top-level packages follow cohesive search capabilities. Image/OCR/shape processing, progressive checkpoint handling and concrete external adapters use further nesting where needed. These are cooperating modules within this search server, not separately deployed services or independent DDD bounded contexts.

| Module | Owned models and responsibility | Input -> output |
| --- | --- | --- |
| `chart_interpretation` | `ExtractedChartMetadata`, `ImageShapeExtractionResult`; image admission, OCR, metadata and shape extraction | Request metadata/image -> interpreted metadata and image candle points |
| `search_intent` | `SearchIntentResolution`; supported intent, scope and effective-option resolution | User conditions and metadata -> structured intent and resolved scope policy |
| `query_preparation` | `ResolvedQuerySource`, `PreparedQuery`, `PreparationFailure`; DB/image source choice, tail preparation, feature assembly and projection | Metadata, market identity and image -> prepared pattern or explicit failure |
| `similarity_search` | `SearchOptions`, `CandidateSegment`, `RankingWeights`, `RankedCandidate`, `SearchExecutionResult`; candidate-read port, filtering, similarity calculation and ranking | Feature, candle loader and options -> ranked results/status/warnings |
| `market_data` | `Candle`, `CandidateListingRecord`, `MarketSymbol`, `ResolvedMarketSymbol`; candle/symbol-read ports and listing/identity policy | Symbol/time/market identity -> resolved listing and source candles |
| `candle_features` | `CandleFeaturePoint`, `WindowFeature`, feature version and window constants; shared fixed-window encoding | Candles or feature points -> validated window embedding |
| `application` | Integrated/progressive orchestration, response mapping, checkpoint validation and dependency assembly | Validated exchange request -> validated exchange response |
| `contracts` | Existing Pydantic exchange schemas and context schema version | Common request/response, warning and checkpoint contracts |
| `api` | FastAPI routes, multipart parsing and HTTP error conversion | HTTP -> application calls |
| `adapters` | Shared PostgreSQL, Redis and OpenAI connections; Redis idempotency storage | Provider/database operations with existing timeouts and lifecycle |
| `core` | Configuration, concurrency, deadlines, idempotency coordination and monitoring | Runtime controls shared across flows |
| `shared` | Small common enums, result limits, numeric/validation helpers and typed I/O errors | Values and errors without pipeline or external-I/O dependencies |

### Ownership and import direction

- `application/bootstrap.py` owns concrete implementation selection and object assembly. `create_analysis_service` uses runtime settings; `build_analysis_service` accepts explicit overrides with local defaults. `AnalysisService` receives its components explicitly and coordinates requests without constructing adapters. In-memory defaults and development-adapter warning semantics remain unchanged; warning objects are created per response.
- Feature logic imports market/candidate read ports and models, never HTTP routes, application orchestration or concrete adapters. `market_data/ports.py` owns candle/symbol read contracts; `similarity_search/ports.py` owns candidate retrieval and its feature-table error.
- Each feature keeps its own I/O implementation nearby: `chart_interpretation/adapters` for OpenAI metadata, `search_intent/adapters` for OpenAI intent, and `market_data/adapters` / `similarity_search/adapters` for PostgreSQL and memory reads. They use the shared connections in `adapters`; SQL remains in adapters and shared candidate filtering remains in `similarity_search/candidate_policy.py`.
- `candle_features` depends only on market candle models and small shared values. Both chart shape extraction and candidate reranking need the same encoding, so placing it inside `query_preparation` would introduce a reverse dependency on query preparation.
- `query_preparation` consumes chart interpretation, market contracts and pattern encoding. `similarity_search` consumes market/pattern models and candidate contracts; it does not call query preparation. `search_intent/options.py` owns pure timeframe, result-budget and metadata classification policies. `application/search_options.py` maps integrated/progressive requests and checkpoints into the `SearchOptions` model owned by similarity search.
- `contracts` retains stable Pydantic exchange schemas. Ranking consumes internal `RankingWeights` and returns `RankedCandidate` with `SimilarityScores`; `application/search_mapping.py` converts weights and creates external results, listing metadata, chart references and explanation text. Common warnings and some feature inputs still use shared contracts; complete isolation of every feature from exchange schemas is not claimed.
- `SearchEngineRegistry` selects internal candidate/ranking runtimes only; it does not accept or modify HTTP request models. `AnalysisService` applies request policies supplied by `bootstrap.py`, including V2 omitted-weight defaults.
- V1/V2 PostgreSQL repositories live in `adapters/postgres.py` and `adapters/postgres_v2.py`; memory implementations live in `memory.py` and `memory_v2.py`. Shared row conversion/candle loading belongs to `postgres_rows.py`, table/filter helpers to `postgres_filters.py`, V2 SQL to `postgres_v2_query.py`, and DB-row lane fusion to `postgres_fusion.py`. Database column names do not enter `retrieval_policy.py`.
- Package initializers contain responsibility descriptions only. Import the owning module directly; there are no old-path compatibility re-exports.

`tests/test_package_boundaries.py` enforces feature-to-adapter direction, shared-value independence, absence of import cycles, ranking independence from wire contracts, and orchestration independence from concrete adapters. `tests/test_application_boundaries.py` checks result mapping, early image rejection, checkpoint binding, source-specific candle restoration and response isolation. HTTP schemas, checkpoint/feature versions, effective-option hashing, scoring calculations and provider behavior remain unchanged; DB retry boundaries are described in [runtime](RUNTIME.md).

### Class responsibility boundaries

| Component | Responsibility |
| --- | --- |
| `SearchRequestResolver` | Image admission, metadata/intent/catalog interpretation and input/scope validation; returns `ResolvedSearchRequest` or `RequestResolutionFailure`, without constructing external responses |
| `QueryPreparationService` | Coordinates injected `QuerySourceResolver` and `QueryFeatureAssembler` |
| `SearchExecutionService` | Candidate retrieval, typed failure conversion, deferred source-candle loading, reranking and final result limits |
| `RankingService` | Executes an injected `RankingStrategy`, sorts with its tie policy and assigns ranks |
| `V1RankingStrategy` / `V2RankingStrategy` | Separate legacy and DTW scoring, weight handling and tie policies |
| `SearchResponseMapper` / `search_mapping.py` | External status, result, warning and explanation mapping |
| `SearchCheckpointBuilder` | Input-pattern and context construction, market identity compatibility, effective options and V2 hash binding |
| `QueryCandleLoader` / `restoration.py` | Restores checkpoint features and reloads source candles through a read port when candidate execution requests them |
| `AnalysisService` | Coordinates integrated, input-pattern and results use cases using injected components |
| `bootstrap.py` | Selects adapters and assembles the component graph |

## Assembly and Implementation Entry Points

The FastAPI application constructs one `AnalysisService` object graph from validated startup settings and stores it on application state. Integrated and progressive routes reuse that instance, including repository/provider objects and their internal caches, instead of rebuilding it per request. Invalid backend/provider configuration therefore fails during application creation.

- HTTP parsing and image-input validation: `app/api/multipart_search.py`; endpoint coordination: `app/api/analysis.py` and `app/api/progressive.py`.
- Query preparation: `QuerySourceResolver` owns DB lookup, coverage and source/image selection; `QueryFeatureAssembler` owns tail alignment, feature creation, display projection and confidence. Their internal outcomes are mapped to external responses in application code.
- OCR: `app/chart_interpretation/metadata/chart_metadata_ocr.py` coordinates types, candidate parsing, mobile layout, time-axis inference, confidence and debug output in adjacent modules. Import public names from their owning module. Debug writes are best-effort and must not affect metadata results.
- Shared decoded-image preprocessing and visible bounds: `chart_interpretation/image/preprocessing.py`. Component/pixel counts stay in `image_candle_count.py`; periodic count estimation lives in `periodic_candle_count.py`. Shape value objects live in `shape/shape_models.py`, detection/sampling in `shape_sampling.py`, and normalization, noise cleanup, bucketing and interpolation in `shape_postprocessing.py`. Algorithms and thresholds are preserved.
- Component construction and adapter selection: [bootstrap.py](../../../../app/application/bootstrap.py).
- Integrated/progressive use cases: [analysis_service.py](../../../../app/application/analysis_service.py).
- Ranking coordination: [ranking.py](../../../../app/similarity_search/ranking.py), strategies: `ranking_v1.py` / `ranking_v2.py`; external result conversion: [search_mapping.py](../../../../app/application/search_mapping.py).
- Checkpoint creation and restoration: [checkpoint.py](../../../../app/application/progressive/checkpoint.py), [restoration.py](../../../../app/application/progressive/restoration.py).

## Placement Rules

Put a change in the feature that owns its policy or calculation. Put provider/SQL implementation in that feature's adapters, and shared connections in `app/adapters`. Add HTTP response fields in contracts and application mapping; keep calculation objects independent where that boundary is already established. Add a subpackage when several files form a distinct responsibility; do not recreate global service/model/repository layers inside every feature.


## Feature policy and implementation owners

- [chart_interpretation](../chart_interpretation/POLICY.md)
- [search_intent](../search_intent/POLICY.md)
- [query_preparation](../query_preparation/POLICY.md)
- [candle_features](../candle_features/POLICY.md)
- [similarity_search](../similarity_search/POLICY.md)
- [market_data](../market_data/POLICY.md)
- [application](../application/POLICY.md)
- [Shared runtime implementation](RUNTIME.md)

[Korean counterpart](../../../ko/search-engine/code/CODE_STRUCTURE_ko.md)
