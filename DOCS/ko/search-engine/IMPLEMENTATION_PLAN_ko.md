# 검색엔진 서버 구현 계획

이 문서는 `CORE_ko.md`의 MVP 검색 구조를 기준으로, FastAPI 검색엔진 서버에서 구현할 작업 순서와 현재 진행 상태를 추적한다.

영문 쌍 문서는 `DOCS/eng/search-engine/IMPLEMENTATION_PLAN.md`와 구조를 맞춘다.

## 현재 구현 범위

현재 검색엔진 서버는 PostgreSQL/pgvector adapter와 in-memory 개발 adapter를 함께 가진다. 환경변수에 DB 접속 정보가 있으면 실제 PostgreSQL을 사용하고, 로컬 테스트처럼 DB 접속 정보가 없으면 in-memory adapter로 fallback한다.

구현된 내용:

- `POST /api/v1/analysis/search` 내부 검색 endpoint
- 검색 요청/응답 Pydantic schema
- 검색 상태값
  - `ok`
  - `needs_clarification`
  - `invalid_request`
  - `not_found`
  - `failed`
- MVP interval enum
  - `1h`
  - `4h`
  - `1d`
  - `3d`
  - `1w`
- MVP window size와 stride 상수
  - `12 -> 4`
  - `24 -> 8`
  - `48 -> 16`
  - `96 -> 32`
- candle window embedding v1 생성
  - `price_level`
  - `signed_body_ratio`
  - `upper_wick_ratio`
  - `lower_wick_ratio`
- query candle 수 기반 nearest `window_size` 선택
- fixture 기반 후보 검색 adapter
- PostgreSQL 원본 OHLCV 조회 adapter
- pgvector `embedding <-> query_vector` 후보 검색 adapter
- 후보 원본 candle 기반 2차 reranking
- endpoint와 feature 단위 테스트

## 현재 파이프라인

```text
Spring 내부 요청 형태 수신
-> symbol/interval/date_range 필수값 확인
-> 누락 시 needs_clarification 반환
-> PostgreSQL market data adapter에서 query candle 조회
-> candle window embedding 생성
-> PostgreSQL pgvector adapter에서 1차 후보 검색
-> 후보 candle 기반 reranking
-> 구조화된 AnalysisSearchResponse 반환
```

DB 환경변수가 없거나 `SEARCH_REPOSITORY_BACKEND=memory`이면 같은 흐름을 in-memory fixture adapter로 실행한다.

## 아직 운영 구현이 아닌 부분

아래 항목은 의도적으로 adapter 또는 placeholder로 남겨두었다.

- 운영 DB 연결값 주입과 배포 검증
- 상세 metadata filter SQL 변환
- image OCR/차트 메타정보 인식
- DB 조회 실패 시 image-extracted fallback
- LLM 기반 자연어 intent 해석
- 운영 로깅과 stage별 elapsed time 측정
- request timeout과 외부 dependency error mapping

## 메인서버 의존 작업

메인서버 또는 batch/core 쪽에서 진행해야 하는 작업:

- 원본 candle table과 partition 생성
- `chart_window_feature_12/24/48/96` 부모 테이블 생성
- interval별 feature partition 생성
- pgvector extension과 HNSW index 생성
- 대량 candle window 분할 및 embedding batch 생성
- feature metadata 저장
- FastAPI가 읽을 read-only DB 계정 생성 및 환경변수 주입
- 사용자 인증, 크레딧, 채팅 저장, 결과 저장

## 다음 구현 순서

1. 실제 로컬/운영 DB 환경변수로 search endpoint smoke test를 수행한다.
2. 상세 metadata filter를 SQL 조건으로 확장한다.
3. reranking score 공식을 작은 fixture dataset으로 회귀 검증한다.
4. 이미지 메타정보 추출 인터페이스를 추가한다.
5. DB 조회 실패 시 image-extracted fallback 정책과 품질 기준을 구현한다.
6. stage별 logging과 request tracing을 추가한다.
7. 운영용 error code와 Spring 저장용 response contract를 backend 문서와 맞춘다.

## 테스트 방향

현재 테스트는 DB 없이 아래 범위를 검증한다.

- `needs_clarification` 응답 계약
- memory fixture adapter 기반 성공 응답 계약
- Spring DB 환경변수 재사용 설정
- candle embedding dimension과 price normalization
- 기존 health endpoint

실제 DB adapter가 붙으면 추가할 테스트:

- DB 조회 실패와 timeout
- interval/window별 table routing
- metadata filter 적용
- pgvector 후보 수와 정렬
- reranking score regression
