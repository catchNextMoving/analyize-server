# 검색 엔진 서버 인수인계

## 현재 기준

- 활성 branch: `refactor/search-contract-hardening`
- Pull request: `develop` 대상 [#8](https://github.com/catchNextMoving/analyize-server/pull/8)
- Service: FastAPI 검색 엔진 서버
- 활성 profile: `FIXED_WINDOW`
- Feature/context version: `chart-window-v1` / `chart-search-context-v1`

이 branch에는 검색 서버 전체 리팩토링이 포함돼 있다. 과거 OpenAI-first MVP나 monolithic `AnalysisService` 구조에서 다시 시작하지 않는다.

## 현재 구조

```text
HTTP 경계
-> SearchRequestResolver
-> QueryPreparationService
-> SearchExecutionService
-> SearchResponseMapper
```

- Local OpenCV/RapidOCR metadata extraction이 안전한 기본값이다.
- OpenAI metadata·intent provider는 선택 사항이며 application lifetime client를 공유한다.
- PostgreSQL은 source candle, feature table, candidate candle을 read-only로 조회한다.
- 검색 전용 Redis가 progressive stage 멱등성을 소유한다.
- Integrated와 progressive flow가 search option policy와 candidate/ranking 실행을 공유한다.
- 후보 검색은 불완전한 candle window를 제외한 뒤 유효 후보 목표값을 채운다.
- 잘못된 외부 candle row는 raw HTTP 500이 아니라 typed repository failure가 된다.

## 공개 Endpoint

```text
POST /api/v1/searches
POST /api/v1/searches/input-pattern
POST /api/v1/searches/results
POST /api/v1/analysis/search
GET  /api/v1/health
GET  /api/v1/health/readiness
```

외부 계약을 변경하기 전에 `DOCS/ko/search-engine/application/integration/API_CONTRACT_ko.md`와 `DOCS/ko/search-engine/application/integration/PROGRESSIVE_ENDPOINTS_ko.md`를 확인한다.

## 로컬 Runtime

권장 로컬 dependency:

```text
PostgreSQL: .env profile 변수로 설정
검색 멱등성 Redis: 127.0.0.1:6380
검색 서버: 127.0.0.1:8000
```

안전한 기본값은 `local_ocr`, heuristic intent, staged progressive/idempotency flag다. Application은 활성 dependency 설정을 startup에서 검증하고 `/api/v1/health/readiness`로 설정된 dependency 상태를 노출한다.

## 남은 작업

- Spring progressive V2와 required-idempotency rollout을 관찰하고 완료한다.
- 대표 live market data로 fixed feature table을 생성하고 검증한다.
- production 유사 응답 크기, latency, 후보 보충 빈도, 결과 품질을 측정한다.
- OCR/image와 ranking regression dataset을 확장한다.
- 미래 feature, context, ranking, data version migration 정책을 정한다.

## 문서 지도

- `DOCS/ko/search-engine/INDEX_ko.md`: 현재 기능별 정책과 문서 안내
- `DOCS/ko/search-engine/PIPELINE_ko.md`: 현재 내부 flow
- `DOCS/ko/search-engine/application/integration/API_CONTRACT_ko.md`: 공개 request/response 계약
- `DOCS/ko/search-engine/application/integration/SPRING_INTEGRATION_ko.md`: Spring/Search 프로젝트 간 계약
- `DOCS/ko/search-engine/operations/SERVER_OPERATIONS_ko.md`: 로컬·배포 운영
- `DOCS/ko/search-engine/ROADMAP_ko.md`: 현재 상태와 남은 작업
- `DOCS/ko/refactoring/FULL_CODEBASE_REFACTORING_ko.md`: 완료된 리팩토링 감사 기록

영문·한국어 쌍 문서를 동기화한다. `README.md`는 명시적으로 요청받은 경우에만 변경한다.
