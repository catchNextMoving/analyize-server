# 검색엔진 코드 구조

코드를 어떤 기준으로 나눴는지, 각 모듈이 어떤 모델과 책임을 소유하는지, 변경할 코드를 어디에 둘지 설명한다. 실행 과정은 [파이프라인](../PIPELINE_ko.md), 개발자 검증 방법은 [로컬 검증](../chart_interpretation/code/LOCAL_VERIFICATION_ko.md)을 참고한다.

영문 문서: [Code structure](../../../eng/search-engine/code/CODE_STRUCTURE.md)

## 패키지 구성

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

## 기능 모듈과 의존 관계

`candle_features`는 캔들의 가격 위치, 몸통, 위·아래 꼬리를 숫자로 표현한다. 예를 들어 24개 캔들 구간은 96개의 값으로 표현되며, 검색 입력과 과거 후보가 이 규칙을 공유한다. `query_preparation`은 이번 요청에 쓸 원본(DB 캔들, 이미지 또는 둘의 조합)을 선택하고, 이 규칙으로 만든 검색 벡터와 화면에 표시할 가격선을 `PreparedQuery`에 담는다.

최상위 패키지는 응집된 검색 기능을 기준으로 나눈다. 이미지·OCR·형상 처리, 단계별 체크포인트 처리와 구체적인 외부 연동처럼 필요한 부분만 추가로 중첩한다. 이들은 검색 서버 안에서 협력하는 모듈이며, 독립 배포 서비스나 별도 DDD Bounded Context를 뜻하지 않는다.

| 모듈 | 소유 모델과 책임 | 입력 -> 출력 |
| --- | --- | --- |
| `chart_interpretation` | `ExtractedChartMetadata`, `ImageShapeExtractionResult`; 이미지 판별, OCR, 메타데이터·형상 추출 | 요청 메타데이터·이미지 -> 해석된 정보와 이미지 캔들 포인트 |
| `search_intent` | `SearchIntentResolution`; 지원 의도·범위·유효 옵션 해석 | 사용자 조건과 메타데이터 -> 구조화 의도와 해석된 범위 정책 |
| `query_preparation` | `ResolvedQuerySource`, `PreparedQuery`, `PreparationFailure`; DB·이미지 선택, 꼬리 구간 준비, feature 조립·투영 | 메타데이터·시장 식별자·이미지 -> 준비된 패턴 또는 명시적 실패 |
| `similarity_search` | `SearchOptions`, `CandidateSegment`, `RankingWeights`, `RankedCandidate`, `SearchExecutionResult`; 후보 조회 계약, 필터, 유사도 계산·재정렬 | feature·캔들 로더·옵션 -> 순위 결과·상태·경고 |
| `market_data` | `Candle`, `CandidateListingRecord`, `MarketSymbol`, `ResolvedMarketSymbol`; 캔들·종목 조회 계약과 listing·시장 식별 정책 | 종목·시간·시장 식별자 -> 해석된 listing과 원본 캔들 |
| `candle_features` | `CandleFeaturePoint`, `WindowFeature`, feature 버전과 구간 상수; 공유 고정 구간 인코딩 | 캔들 또는 feature 포인트 -> 검증된 구간 임베딩 |
| `application` | 통합·단계별 흐름 조율, 응답 매핑, 체크포인트 검증과 의존성 조립 | 검증된 교환 요청 -> 검증된 교환 응답 |
| `contracts` | 기존 Pydantic 교환 스키마와 context schema 버전 | 공통 요청·응답·경고·체크포인트 계약 |
| `api` | FastAPI 라우트, multipart 해석과 HTTP 오류 변환 | HTTP -> 애플리케이션 호출 |
| `adapters` | 공유 PostgreSQL·Redis·OpenAI 연결과 Redis 멱등 저장소 | 기존 timeout·수명 주기를 적용한 provider·DB 호출 |
| `core` | 설정, 동시성, deadline, 멱등 실행 조율과 모니터링 | 흐름 전반에서 공유하는 실행 제어 |
| `shared` | 작은 공통 enum, 결과 개수 제한, 수치·검증 함수와 I/O 오류 타입 | 파이프라인·외부 I/O에 의존하지 않는 값과 오류 |

### 소유권과 import 방향

- `application/bootstrap.py`가 구체 구현 선택과 객체 조립을 담당한다. `create_analysis_service`는 실행 설정을 사용하고, `build_analysis_service`는 명시적 주입값과 로컬 기본값을 조립한다. `AnalysisService`는 필요한 컴포넌트를 주입받아 어댑터를 생성하지 않고 흐름을 조정한다. 인메모리 기본값과 개발 어댑터 경고 의미는 유지하며, 경고 객체는 응답마다 생성한다.
- 기능 로직은 시장·후보 조회 인터페이스와 모델을 참조하며 HTTP 라우트, 애플리케이션 조율 코드, 구체 어댑터를 import하지 않는다. `market_data/ports.py`가 캔들·종목 조회 계약을, `similarity_search/ports.py`가 후보 조회와 feature table 오류를 소유한다.
- 각 기능의 I/O 구현은 가까이 둔다. `chart_interpretation/adapters`는 OpenAI 메타데이터, `search_intent/adapters`는 OpenAI 의도 해석, `market_data/adapters`와 `similarity_search/adapters`는 PostgreSQL·메모리 조회를 담당한다. 이들은 `adapters`의 공유 연결을 사용한다. SQL은 어댑터에 두고 공통 후보 필터는 `similarity_search/candidate_policy.py`에 둔다.
- `candle_features`는 시장 캔들 모델과 작은 공통 값에만 의존한다. 차트 형상 추출과 후보 재정렬이 동일한 인코딩을 사용하므로, 이를 `query_preparation` 안에 두어 입력 준비 기능으로 역의존하지 않게 한다.
- `query_preparation`은 차트 해석, 시장 계약, 패턴 인코딩을 사용한다. `similarity_search`는 시장·패턴 모델과 후보 계약을 사용하며 입력 준비를 호출하지 않는다. `search_intent/options.py`는 시간 단위·결과 예산·메타데이터 분류의 순수 정책을 소유한다. `application/search_options.py`가 통합·단계별 요청과 체크포인트를 유사도 검색의 `SearchOptions`로 변환한다.
- `contracts`에는 안정된 Pydantic 교환 스키마를 유지한다. 재정렬은 내부 `RankingWeights`를 받아 `SimilarityScores`를 가진 `RankedCandidate`를 반환한다. `application/search_mapping.py`가 가중치를 변환하고 외부 결과, 종목 메타데이터, 차트 참조와 설명 문구를 생성한다. 공통 경고와 일부 기능 입력은 교환 계약을 계속 사용하므로 모든 기능이 교환 스키마에서 완전히 독립했다는 의미는 아니다.
- `SearchEngineRegistry`는 내부 후보 조회·랭킹 구현만 선택하며 HTTP 요청 모델을 받거나 수정하지 않는다. `AnalysisService`는 `bootstrap.py`가 전달한 요청 정책을 적용하며 V2의 생략된 가중치 기본값도 여기서 처리한다.
- V1/V2 PostgreSQL 저장소는 `adapters/postgres.py`와 `adapters/postgres_v2.py`, 메모리 구현은 `memory.py`와 `memory_v2.py`에 둔다. 공통 행 변환·캔들 로딩은 `postgres_rows.py`, 테이블·필터 도우미는 `postgres_filters.py`, V2 SQL은 `postgres_v2_query.py`, DB 행의 lane 병합은 `postgres_fusion.py`가 소유한다. `retrieval_policy.py`는 DB 컬럼명을 알지 않는다.
- 패키지 초기화 파일에는 책임 설명만 두고 실제 소유 모듈에서 직접 import한다. 이전 경로를 재노출하는 호환 모듈은 두지 않는다.

`tests/test_package_boundaries.py`는 기능과 어댑터의 의존 방향, 공통 값의 독립성, 순환 import 부재, 랭킹의 교환 계약 독립성, 흐름 조정의 구체 어댑터 독립성을 검사한다. `tests/test_application_boundaries.py`는 결과 매핑, 이미지 조기 거부, 체크포인트 결합, 소스별 캔들 복원과 응답 간 독립성을 검사한다. HTTP 스키마, 체크포인트·feature 버전, 유효 옵션 hash, 점수 계산과 provider 동작은 유지한다. DB 재시도 경계는 [실행 환경](RUNTIME_ko.md)에서 설명한다.

### 클래스 책임 경계

| 컴포넌트 | 책임 |
| --- | --- |
| `SearchRequestResolver` | 이미지 검증, 메타데이터·의도·종목 해석과 입력·범위 검증. 외부 응답을 생성하지 않고 `ResolvedSearchRequest` 또는 `RequestResolutionFailure` 반환 |
| `QueryPreparationService` | 주입받은 `QuerySourceResolver`와 `QueryFeatureAssembler` 조정 |
| `SearchExecutionService` | 후보 조회, 오류 타입 변환, 지연 소스 캔들 조회, 재정렬과 최종 결과 개수 제한 |
| `RankingService` | 주입받은 `RankingStrategy` 실행, 전략별 동점 정렬과 순위 부여 |
| `V1RankingStrategy` / `V2RankingStrategy` | 기존 방식과 DTW 점수 계산, 가중치 처리, 동점 정책의 개별 구현 |
| `SearchResponseMapper` / `search_mapping.py` | 외부 상태·결과·경고·설명 매핑 |
| `SearchCheckpointBuilder` | 입력 패턴·컨텍스트 구성, 시장 식별자 호환 처리, 유효 옵션과 V2 hash 결합 |
| `QueryCandleLoader` / `restoration.py` | 체크포인트 feature 복원과 후보 실행 단계가 요청할 때 조회 포트를 통한 소스 캔들 재조회 |
| `AnalysisService` | 주입받은 컴포넌트로 통합·입력 패턴·결과 유스케이스 조정 |
| `bootstrap.py` | 어댑터 선택과 컴포넌트 조립 |

## 객체 조립과 주요 코드 진입점

FastAPI application은 startup에서 검증한 설정으로 `AnalysisService` 객체 graph를 한 번 구성해 application state에 저장한다. integrated와 progressive route는 요청마다 다시 만들지 않고 repository/provider 객체와 내부 cache를 포함한 같은 instance를 재사용한다. 따라서 잘못된 backend/provider 구성은 첫 검색이 아니라 application 생성 시 실패한다.

- HTTP 해석과 이미지 입력 검증: `app/api/multipart_search.py`. 엔드포인트 조정: `app/api/analysis.py`, `app/api/progressive.py`.
- 입력 준비: `QuerySourceResolver`가 DB 조회·coverage·원본 선택·이미지 획득을, `QueryFeatureAssembler`가 꼬리 정렬·특징 생성·표시 투영·신뢰도를 담당한다. 내부 처리 결과는 application 코드에서 외부 응답으로 매핑한다.
- OCR: `app/chart_interpretation/metadata/chart_metadata_ocr.py`는 흐름을 조정하고, 인접 모듈이 타입·후보 해석·모바일 레이아웃·시간축·신뢰도·디버그 출력을 나눠 맡는다. 공개 이름은 소유 모듈에서 직접 import한다. 디버그 기록 실패는 메타데이터 결과에 영향을 주지 않는다.
- 디코딩된 이미지의 공통 전처리와 가시 영역은 `chart_interpretation/image/preprocessing.py`가 소유한다. 컴포넌트·픽셀 개수 추정은 `image_candle_count.py`, 주기 기반 추정은 `periodic_candle_count.py`에 둔다. 형상 값 객체는 `shape/shape_models.py`, 검출·샘플링은 `shape_sampling.py`, 정규화·노이즈 제거·버킷 선택·보간은 `shape_postprocessing.py`가 담당한다. 알고리즘과 임계값은 유지한다.
- 컴포넌트 생성과 어댑터 선택: [bootstrap.py](../../../../app/application/bootstrap.py).
- 통합·단계별 유스케이스: [analysis_service.py](../../../../app/application/analysis_service.py).
- 랭킹 조정: [ranking.py](../../../../app/similarity_search/ranking.py). 전략: `ranking_v1.py` / `ranking_v2.py`. 외부 결과 변환: [search_mapping.py](../../../../app/application/search_mapping.py).
- 체크포인트 생성·복원: [checkpoint.py](../../../../app/application/progressive/checkpoint.py), [restoration.py](../../../../app/application/progressive/restoration.py).

## 새 코드를 배치하는 기준

계산이나 정책 변경은 이를 소유한 기능에 둔다. 제공자 호출·SQL 구현은 해당 기능의 adapters에, 공유 연결은 `app/adapters`에 둔다. 외부 응답 필드는 contracts와 application 매핑에서 다루고, 이미 분리한 계산 객체와 응답 계약의 경계를 유지한다. 여러 파일이 하나의 구별되는 책임을 이룰 때 하위 패키지를 추가하며, 모든 기능 안에 service/model/repository 계층을 일률적으로 반복하지 않는다.


## 기능별 정책과 구현 문서

- [chart_interpretation](../chart_interpretation/POLICY_ko.md)
- [search_intent](../search_intent/POLICY_ko.md)
- [query_preparation](../query_preparation/POLICY_ko.md)
- [candle_features](../candle_features/POLICY_ko.md)
- [similarity_search](../similarity_search/POLICY_ko.md)
- [market_data](../market_data/POLICY_ko.md)
- [application](../application/POLICY_ko.md)
- [공유 실행 환경 구현](RUNTIME_ko.md)

[영문 문서](../../../eng/search-engine/code/CODE_STRUCTURE.md)
