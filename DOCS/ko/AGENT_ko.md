# AGENT_CONTEXT

- 프로젝트명: `catchnexttrading`
- 현재 코드베이스: `analyze`
- 이 저장소는 Catch Next Trading 서비스의 Python FastAPI 분석 서버다.
- 이 프로젝트에서 사용하는 서버 호칭: `검색엔진 서버`.

## 프로젝트 개요
`catchnexttrading`은 과거 암호화폐 차트 유사 구간 검색 서비스다.

사용자는 차트 이미지와 자연어 요청을 함께 보낸다. 서비스는 이미지 속 차트 맥락과 사용자가 글로 설명한 의도를 함께 해석한 뒤, Binance 과거 candle 데이터에서 유사한 움직임을 보였던 과거 구간을 찾는다. 목적은 직접적인 매매 신호 제공이 아니다. 비슷한 시장 구조가 과거에 나타났을 때 이후 어떤 움직임이 있었는지 참고할 수 있게 하는 것이다.

FastAPI 분석 서버는 Spring Boot 백엔드보다 Python에서 처리하기 좋은 분석 중심 작업을 담당한다. 여기에는 차트 이미지 처리, 멀티모달 요청 해석 보조, feature 추출, 패턴/event 감지, 유사도 계산, 검색 결과 랭킹이 포함된다.

전체 시스템은 아래 컴포넌트로 나뉜다.

- Spring Boot API 서버(`weasel-api`): 사용자-facing REST API, OAuth 세션 인증, 채팅 이력, 토큰/크레딧 로직, 요청 검증, 프론트엔드 연동.
- Spring Boot batch 서버(`weasel-batch`): Binance 과거 시장 데이터 수집, candle 파티션 준비, 파생 candle 집계.
- Spring Boot core 모듈(`weasel-core`): 사용자, 마켓, 채팅, 향후 검색 메타데이터를 위한 공통 도메인 모델, repository, Flyway migration.
- Python FastAPI 분석 서버(`analyze`, 이 프로젝트에서는 `검색엔진 서버`라고 부름): 차트 이미지 분석, 패턴 feature 추출, 유사도 검색/랭킹 로직, 구조화된 분석 결과 생성.
- React 프론트엔드: 채팅형 차트 분석 워크스페이스, 이미지 첨부, 사용자 프롬프트 입력, 이력 탐색, 결과 시각화.

분석 서버는 공개 사용자 API가 아니라 Spring API 뒤의 내부 서비스로 취급한다. 사용자 식별, 권한 검증, 결제/토큰 차감, 채팅 저장, 첨부 이미지 소유권 관리는 Spring 백엔드 책임이다. FastAPI 서비스는 이미 인증/권한 검증이 끝난 분석 요청을 받아 구조화된 결과를 반환하고, 백엔드는 그 결과를 저장해 사용자에게 보여준다.

## FastAPI 서버 개발 컨벤션

이 서버는 일반적인 CRUD 백엔드라기보다 분석 파이프라인에 가까운 내부 서비스다. 따라서 컨벤션의 목표는 기능을 빠르게 붙이는 것보다, 분석 로직이 커져도 API 계약, 데이터 모델, 검색 알고리즘, 외부 연동 코드가 서로 엉키지 않게 유지하는 것이다.

### 기본 원칙

- FastAPI는 HTTP 입출력과 의존성 조립에 집중한다. 실제 분석 판단, feature 추출, 유사도 계산은 라우터 안에 직접 넣지 않는다.
- Spring API가 사용자-facing 상태를 소유한다. FastAPI는 사용자 세션, 권한, 결제, 크레딧 차감, 채팅 저장을 직접 처리하지 않는다.
- 모든 API 응답은 사람이 읽는 설명문보다 구조화된 JSON을 우선한다. 프론트엔드 표시와 Spring 저장을 모두 고려해야 한다.
- 불확실한 입력은 임의로 추측하지 않는다. symbol, timeframe, image reference처럼 분석 품질에 영향을 주는 값이 부족하면 `failed` 또는 `needs_clarification` 같은 명시적 상태로 반환한다.
- 분석 결과는 재현 가능해야 한다. 같은 입력과 같은 데이터 버전이면 가능한 한 같은 결과가 나오도록 random seed, 모델 버전, feature 버전, 검색 옵션을 기록할 수 있게 설계한다.

### 권장 디렉터리 구조

초기에는 작게 시작하되, 기능이 늘어나면 아래 방향으로 확장한다.

```text
app/
  main.py                  # FastAPI 앱 생성, 미들웨어, 라우터 등록
  api/
    health.py              # health/readiness 같은 운영용 엔드포인트
    analysis.py            # Spring 내부 분석 요청 엔드포인트
  schemas/
    analysis.py            # 요청/응답 Pydantic 모델
    common.py              # 공통 상태, 오류, 페이지/옵션 모델
  services/
    analysis_service.py    # 분석 요청 전체 흐름 조율
    ranking_service.py     # 후보 점수화와 랭킹
  domain/
    models.py              # HTTP와 무관한 내부 도메인 모델
    enums.py               # 상태, timeframe, market scope 등
  features/
    chart_image.py         # 이미지 기반 feature 추출
    candle_window.py       # candle window feature 추출
  search/
    similarity.py          # 유사도 계산
    candidates.py          # 후보 구간 조회/필터링
  clients/
    spring.py              # 필요 시 Spring 내부 API 호출
    storage.py             # 이미지/object storage 접근
  repositories/
    market_data.py         # DB/read model 접근이 필요할 때
  core/
    config.py              # 환경 설정
    logging.py             # 로깅 설정
    errors.py              # 공통 예외와 에러 변환
```

처음부터 모든 폴더를 만들 필요는 없다. 다만 새 코드가 어디에 들어가야 할지 애매하면, HTTP 요청/응답은 `api`와 `schemas`, 비즈니스 흐름은 `services`, 순수 계산은 `features` 또는 `search`, 외부 연동은 `clients` 또는 `repositories`로 나눈다.

### 라우터 규칙

- 라우터 함수는 얇게 유지한다. 입력 모델을 받고, 서비스 함수를 호출하고, 응답 모델을 반환하는 역할만 맡긴다.
- URL은 버전 prefix 아래에 둔다. 예: `/api/v1/analysis/search`.
- 사용자 공개 API처럼 설계하지 않는다. 이 서버의 호출자는 기본적으로 Spring API다.
- endpoint 이름은 동사보다 분석 작업 단위가 드러나게 정한다. 예: `POST /analysis/search`, `POST /analysis/extract-features`.
- 라우터에서 직접 DB, 파일 시스템, 모델 추론, 유사도 계산을 수행하지 않는다.

### Pydantic 스키마 규칙

- 외부로 들어오고 나가는 데이터는 반드시 Pydantic 모델로 정의한다.
- 요청 모델과 응답 모델을 분리한다. 내부 계산 모델을 그대로 API 응답으로 노출하지 않는다.
- 필드 이름은 Spring/프론트엔드와 맞추기 위해 `snake_case`를 기본으로 한다.
- 응답에는 최소한 `status`, `warnings`를 포함할 수 있게 설계한다.
- 날짜/시간은 timezone이 있는 ISO 8601 문자열로 직렬화되는 `datetime`을 사용한다.
- score 값은 의미 범위를 문서화한다. 예: `0.0`부터 `1.0`까지, 클수록 유사함.

### 서비스 계층 규칙

- 서비스는 하나의 use case를 조율한다. 예: 분석 요청 검증, 이미지 feature 추출, 후보 검색, 랭킹, 응답 조립.
- 서비스는 FastAPI의 `Request`, `Response`, `Depends`에 직접 의존하지 않게 유지한다.
- 분석 파이프라인 단계는 가능한 한 작은 함수로 나눈다. 나중에 모델 교체나 feature 버전 변경이 쉬워야 한다.
- 무거운 작업은 timeout, 입력 크기 제한, 추적 가능한 request id를 고려한다.

### 외부 의존성 규칙

- Spring, object storage, database, LLM/model provider, Binance 데이터 접근은 `clients` 또는 `repositories`로 격리한다.
- 외부 호출 함수는 timeout을 반드시 둔다.
- 외부 호출 실패는 원본 예외를 그대로 노출하지 말고, 구조화된 내부 오류로 변환한다.
- 사용자-facing 데이터 쓰기는 Spring을 통해 처리한다. FastAPI가 직접 쓰는 데이터는 분석 캐시, feature index, read model처럼 분석 서버 책임으로 제한한다.

### 에러와 상태 규칙

- 일반적인 예외 문자열 대신 상태를 명확히 나눈다.

```text
ok
needs_clarification
invalid_request
not_found
failed
```

- 입력 부족, 이미지 분석 실패, 후보 없음, 외부 데이터 접근 실패는 서로 다른 상태나 오류 코드로 구분한다.
- 분석 품질에 영향을 주는 문제는 `warnings`에 담는다. 예: 낮은 이미지 해상도, symbol 불확실, timeframe 추정.

### 설정 규칙

- 환경별 값은 `core/config.py`에서 한곳으로 모은다.
- 코드에 URL, API key, DB 접속 정보, 모델 경로를 하드코딩하지 않는다.
- `.env.example`에는 필요한 환경 변수 이름과 안전한 예시만 둔다.
- 운영 기본값과 로컬 개발 기본값을 구분한다.

### 로깅 규칙

- `request_id`, `thread_id`, `user_message_id`를 로그 추적 키로 사용한다.
- 이미지 원본 URL, 사용자 프롬프트 전문, 인증 토큰, 개인 식별 정보는 로그에 남기지 않는다.
- 분석 단계별 소요 시간을 남긴다. 예: 이미지 전처리, feature 추출, 후보 검색, 랭킹.
- 오류 로그에는 어떤 단계에서 실패했는지 드러나야 한다.

### 테스트 규칙

- 라우터 테스트는 FastAPI `TestClient`로 요청/응답 계약을 검증한다.
- 서비스 테스트는 외부 의존성을 mock/fake로 대체하고 분석 흐름을 검증한다.
- 순수 계산 함수는 입력과 출력이 분명한 단위 테스트를 작성한다.
- 후보 랭킹이나 유사도 계산은 작은 fixture 데이터로 회귀 테스트를 둔다.
- 새 API를 추가하면 최소한 성공 케이스와 대표 실패 케이스를 함께 테스트한다.

### 비동기 처리 규칙

- HTTP 요청 안에서 끝낼 수 있는 짧은 작업은 동기 응답으로 처리한다.
- 이미지 처리, 대량 후보 검색, 모델 추론처럼 오래 걸릴 수 있는 작업은 나중에 job 기반 비동기 처리로 분리할 수 있게 설계한다.
- CPU-bound 연산은 `async def`만 붙인다고 빨라지지 않는다. 필요하면 별도 worker, process pool, batch job, vector index를 고려한다.

### 네이밍 규칙

- Python 파일, 함수, 변수는 `snake_case`를 사용한다.
- Pydantic 모델과 클래스는 `PascalCase`를 사용한다.
- API 상태 문자열은 소문자 `snake_case`를 사용한다.
- feature 이름과 ranking metric 이름은 문서와 코드에서 같은 명칭을 유지한다.

### 문서화 규칙

- 프로젝트 문서를 새로 추가하거나 의미 있게 수정할 때는 영문 문서와 한국어 문서를 함께 진행한다.
- 문서는 `DOCS/eng/...`와 `DOCS/ko/...`를 쌍으로 맞춰 관리한다. 한국어 파일은 주변 문서 관례에 맞춰 `_ko` 접미사를 사용한다.
- 문서가 커지거나 독립적인 도메인을 다룰 때는 하나의 문서에 섞어 넣지 말고, 필요에 따라 `DOCS/eng/search-engine/`, `DOCS/ko/search-engine/` 같은 전용 패키지 또는 하위 디렉터리로 나눈다.
- 쌍으로 존재하는 문서는 직역이 아니어도 구조, 제목, 의도가 서로 어긋나지 않게 유지한다.

### 브랜치와 풀 리퀘스트 작업 흐름

- 사용자가 예외를 명시적으로 요청하지 않는 한 `main`에서 구현이나 문서 변경을 직접 진행하지 않는다.
- 변경 작업을 시작하기 전에 `main`을 최신화하고 작업 트리가 안전한지 확인한 뒤, 작업 목적에 맞는 브랜치를 생성한다.
- 변경 성격에 맞는 conventional branch prefix를 사용한다: `feature/`, `fix/`, `perf/`, `refactor/`, `docs/`, `test/`, `chore/`, `build/`, `hotfix/`.
- prefix 뒤의 브랜치 이름은 소문자 kebab-case로 작성한다. 예: `feature/parallel-search-requests`.
- 사용자가 명시적으로 요청하지 않는 한 `codex/` prefix를 사용하지 않는다.
- 하나의 브랜치는 리뷰 가능한 하나의 목적에 집중한다. 관련 없는 작업은 별도 브랜치나 커밋으로 나눈다.
- 구현 후 적절한 범위의 테스트를 실행하고, 아래 커밋 규칙에 따라 커밋한 뒤 브랜치를 push하고 `main` 대상 pull request를 생성한다.
- 필수 검사와 리뷰를 통과한 뒤 pull request를 통해 `main`에 merge한다. 구현 커밋을 `main`에 직접 push하지 않는다.
- pull request가 merge되면 `main`으로 돌아가 원격 최신 상태로 갱신하고, merge된 로컬·원격 작업 브랜치를 삭제한다.

### 커밋 규칙

- 커밋 제목은 `feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`, `build:` 같은 영어 conventional-style prefix로 시작한다.
- prefix 뒤의 커밋 제목 본문은 반드시 한국어로 작성한다.
- 예시: `feat: 검색엔진 MVP 기반 추가`.
- 서로 관련 없는 변경은 리뷰하기 쉽도록 여러 커밋으로 나눌 수 있다.
- 하나의 커밋에 부가 설명이 필요하면 `-m`을 여러 번 사용해 제목은 짧게 유지하고 본문에 세부 내용을 적는다.
- 변경 성격에 따라 하나의 집중된 커밋, 여러 개의 작은 커밋, 한국어 본문이 있는 단일 커밋 중 적절한 방식을 선택한다.

### 금지할 패턴

- 라우터 함수 하나에 요청 검증, 이미지 처리, DB 접근, 랭킹, 응답 조립을 모두 넣지 않는다.
- 분석 결과를 자유형 문자열 하나로만 반환하지 않는다.
- Spring이 소유한 사용자 상태를 FastAPI에서 직접 변경하지 않는다.
- 임시 실험 코드를 운영 라우터에 바로 붙이지 않는다.
- 실패를 `500` 하나로 뭉개지 않는다. 호출자인 Spring이 후속 처리를 할 수 있게 의미 있는 상태를 반환한다.
