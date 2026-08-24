# 검색 엔진 서버 구현 계획

이 문서는 FastAPI 검색 엔진 서버의 현재 구현 상태와 남은 작업을 기록한다. 확정된 동작은 `CORE_ko.md`, `PIPELINE_ko.md`, `API_CONTRACT_ko.md`에 두며, 이 문서에는 활성 범위와 실행 가능한 후속 작업만 기록한다.

현재 구현된 검색 profile은 `FIXED_WINDOW`다. `MULTI_SCALE`은 보류 상태이며 활성 API 계약에 포함되지 않는다.

영문 쌍 문서는 `DOCS/eng/search-engine/IMPLEMENTATION_PLAN.md`다.

## 1. 현재 구현

### HTTP와 계약

- Integrated endpoint:
  - `POST /api/v1/searches` multipart 검색
  - `POST /api/v1/analysis/search` 내부 JSON 검색
- Progressive endpoint:
  - `POST /api/v1/searches/input-pattern`
  - `POST /api/v1/searches/results`
- typed liveness와 readiness endpoint
- unknown field 거절, finite number, timezone-aware timestamp, 중첩 domain validation을 적용한 strict Pydantic request/response model
- Domain 상태 `ok`, `needs_clarification`, `invalid_request`, `not_found`, `failed`
- Progressive HTTP `400`/`409`/`503` infrastructure·contract 오류
- V2 `search_context`, effective option, canonical option hash, feature version, context schema version 검증

### Query 준비와 이미지 분석

- request, filename, prompt, local OCR, 선택적 OpenAI vision, market catalog를 통한 metadata 해석
- symbol, interval, date tick, visible date range, candle count, chart region, candle body, wick을 위한 local OpenCV/RapidOCR 추출
- 조작된 metadata를 조용히 만들지 않고 명시적인 이미지 품질·재첨부 결과 반환
- PostgreSQL source OHLCV coverage 선택
- coverage가 그 외에는 충분할 때 최근 DB tail을 이미지 구조로 보정
- crypto source DB에 없는 차트를 위한 image-extracted fixed-window fallback
- 지원 interval: `5m`, `15m`, `30m`, `1h`, `4h`, `1d`, `3d`, `1w`
- 지원 window size: `12`, `24`, `48`, `72`, `96`, `120`, `144`
- candle당 네 값을 사용하는 feature version `chart-window-v1`

### 검색과 랭킹

- window size별 feature table routing과 pgvector L2 후보 검색
- interval, symbol, asset class, instrument type, product form, 기간, quote-volume threshold scope·metadata filter
- Binance `BTCUSDT`, `ETHUSDT` `SPOT`/`USD_M_FUTURES`용 short-interval corpus guard
- 후보 candle batch 조회와 완전성·연속성 검증
- 유효 후보 목표값(`top_k * 10`)을 채우거나 후보가 소진될 때까지 순위 feature row를 page 단위로 추가 조회
- 결정적인 후보·최종 ranking 순서
- price shape, candle shape, wick structure, volume pattern, volatility 기반 source-aware reranking
- integrated와 progressive flow가 공유하는 `SearchExecutionService` 동작

### Runtime과 외부 I/O

- application lifetime `AnalysisService`, PostgreSQL pool, Redis client, 선택적 OpenAI client
- queue 대기 시간을 60초 검색 budget에 포함하는 bounded concurrency
- read-only PostgreSQL session, statement deadline, pool acquire deadline, source candle 결과 제한
- token 일치 완료·해제를 사용하는 전용 Redis 실행 소유권
- 잘못된 DB candle materialization을 포함한 typed provider/repository 실패와 raw 외부 예외 차단
- bounded streaming multipart parsing과 JPEG/PNG byte, pixel, dimension, MIME/signature 검증
- Spring이 호출자이므로 CORS를 의도적으로 설치하지 않음

## 2. 현재 Pipeline

```text
request + 선택 image
-> request/metadata/intent/catalog 해석
-> 필수 scope 검증
-> DB OHLCV 또는 이미지 기반 query 준비
-> fixed-window feature 생성
-> effective search option 구성
-> pgvector 후보 조회
-> 완전 후보 보충과 candle batch 조회
-> source-aware reranking
-> integrated 또는 progressive 응답 mapping
```

두 공개 flow는 query policy와 검색 실행을 공유한다. Progressive `/input-pattern`은 process-independent checkpoint를 반환하고, `/results`는 checkpoint를 검증하며 `db_ohlcv` query라면 최신 DB market data를 다시 읽을 수 있다.

## 3. 활성 Rollout 설정

안전한 로컬 기본값:

```dotenv
SEARCH_REPOSITORY_BACKEND=auto
METADATA_EXTRACTOR_BACKEND=local_ocr
SEARCH_INTENT_RESOLVER_BACKEND=heuristic
PROGRESSIVE_RESPONSE_V2_ENABLED=false
SEARCH_IDEMPOTENCY_REQUIRED=false
```

운영 rollout 순서:

1. PostgreSQL과 검색 전용 멱등성 Redis를 설정한다.
2. Spring과 progressive V2 응답 계약을 활성화하고 관찰한다.
3. 모든 호출자가 stage별 key를 전송한 뒤 필수 `Idempotency-Key` mode를 활성화한다.
4. 이미지 전송이 허용되고 credential이 설정된 경우가 아니면 `hybrid` 또는 `openai` metadata extraction을 비활성 상태로 유지한다.

## 4. 남은 작업

1. Progressive V2와 required-idempotency mode의 운영 rollout 및 관찰을 완료한다.
2. 대표 live market data로 fixed-window feature table을 생성하고 검증한다.
3. production 유사 dataset으로 응답 크기, latency, 후보 제외·보충 빈도, 검색 품질을 측정한다.
4. 추가 거래소, light theme, 저해상도 이미지, crop layout에 대한 local OCR/image-shape regression coverage를 확장한다.
5. price, candle, wick, volume, volatility 동작을 위한 ranking 품질 regression dataset을 구축한다.
6. 미래 feature, context schema, ranking, market data version의 명시적 migration 정책을 정한다.
7. 운영 이미지/provider/search latency가 동기 60초 budget에 더 이상 들어오지 않을 때만 내구성 있는 job flow를 도입한다.

## 5. 보류 범위

- `MULTI_SCALE` feature table과 API profile
- 현재 활성 L2 계약 외 새 distance metric
- Spring 소유 사용자, billing, chat, attachment, 최종 결과 상태의 직접 변경
- 자동화 테스트의 유료 provider 호출

## 6. 검증 Coverage

저장소에는 contract, API, image input, OCR, feature, candidate, ranking, concurrency, PostgreSQL, Redis, provider client, progressive idempotency, structured failure 테스트가 있다. 실제 Redis multi-process 검증은 `SEARCH_IDEMPOTENCY_REDIS_TEST_HOST` 및 관련 환경변수로 opt-in한다. 운영 smoke와 품질 측정은 자동화 테스트를 대체하지 않는 별도 운영 작업이다.
