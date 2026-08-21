# 검색엔진 서버 구현 계획

이 문서는 `CORE_ko.md`의 MVP 검색 구조를 기준으로, FastAPI 검색엔진 서버 안에서 구현할 작업 순서와 현재 진행 상태를 추적한다.

MVP 구현 대상은 `FIXED_WINDOW` profile이다. `MULTI_SCALE`은 문서상 설계 항목으로만 유지하고, 이번 MVP 구현 단위에는 포함하지 않는다.

영문 쌍 문서는 `DOCS/eng/search-engine/IMPLEMENTATION_PLAN.md`와 구조를 맞춘다.

## 현재 구현 범위

구현된 내용:

- `POST /api/v1/analysis/search` JSON 검색 endpoint
- `POST /api/v1/searches` multipart 이미지 검색 endpoint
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
- MVP fixed window size와 stride 상수
  - `12 -> 4`
  - `24 -> 8`
  - `48 -> 16`
  - `96 -> 32`
- candle window embedding v1 생성
  - `price_level`
  - `signed_body_ratio`
  - `upper_wick_ratio`
  - `lower_wick_ratio`
- 실제 OHLC 기반 구조 feature point 생성
- image fallback이 사용할 normalized 구조 feature point 인터페이스
- OpenCV optional image shape extractor 1차 구현
  - 초록/빨강 candle body 색상 mask
  - body/wick 기반 `CandleFeaturePoint` 생성
  - 품질 기준 미달 시 fallback 실패 warning
- query candle 수 기반 nearest `window_size` 선택
- PostgreSQL 원본 OHLCV 조회 adapter
- pgvector `embedding <-> query_vector` 후보 검색 adapter
- metadata filter SQL/adapter 적용
  - 제외 심볼
  - 시장 타입
  - 기간
  - 평균/최대/누적 quote volume
  - volume spike ratio
- in-memory 개발 adapter
- 후보 원본 candle 기반 2차 reranking
- `db_ohlcv`와 `image_extracted` source별 reranking weight 정책
- OpenAI chart metadata extraction adapter
- 로컬 OpenCV/OCR chart metadata extraction adapter
  - RapidOCR ONNX runtime 기반 OCR
  - symbol/interval/x축 tick rule parser
  - x축 tick 위치 기반 visible date range 추정
- 자연어/SearchOption 해석 resolver
  - 기본 `HeuristicSearchIntentResolver`
  - OpenAI structured output 기반 `OpenAISearchIntentResolver`
  - metadata 보완, hard filter, rerank weight 병합
- metadata confidence/uncertain field 정책
  - 낮은 confidence의 필수 metadata는 검색에 사용하지 않음
  - `uncertain_fields`에 필수값이 있으면 `needs_clarification` 경로로 유도
  - 시작/종료 시각 중 하나만 있으면 `partial_date_range`
- endpoint와 feature 단위 테스트

## 현재 서버 내부 파이프라인

상세 결정사항은 `PIPELINE_ko.md`에 둔다.

```text
이미지/요청 수신
-> chart metadata extraction
   -> 운영 설정: OpenAI Responses API structured output
   -> 비용 절감 설정: local OpenCV/OCR extractor
   -> 개발 기본값: request/filename 기반 heuristic extractor
-> natural language search intent resolution
   -> 운영 설정: OpenAI Responses API structured output
   -> 개발 기본값: explicit slot만 처리하는 heuristic resolver
-> symbol/interval/date_range 누락 시 needs_clarification
-> PostgreSQL에서 query 원본 OHLCV 조회
-> 원본 OHLCV가 있으면 db_ohlcv source로 embedding 생성
-> 원본 OHLCV가 없으면 image_extracted fallback 시도
-> fixed_window embedding 생성
-> pgvector 후보 검색
-> 후보 원본 OHLCV 기반 reranking
-> source-aware score 조립
-> AnalysisSearchResponse 반환
```

벡터 feature 데이터가 아직 DB에 없어도 서버 구현은 진행할 수 있다. 이 경우 PostgreSQL 후보 검색 adapter는 fixed feature table 부재를 `feature_table_not_found` warning이 있는 `not_found` 응답으로 변환한다.

## 환경 설정

검색엔진 서버에서 사용하는 주요 환경변수:

```text
SEARCH_REPOSITORY_BACKEND=auto|memory|postgres
METADATA_EXTRACTOR_BACKEND=local_ocr
SEARCH_INTENT_RESOLVER_BACKEND=heuristic|openai
OPENAI_API_KEY=...
OPENAI_METADATA_MODEL=gpt-5.5
OPENAI_INTENT_MODEL=gpt-5.5
OPENAI_REQUEST_TIMEOUT_SECONDS=20
```

metadata extractor는 `METADATA_EXTRACTOR_BACKEND=local_ocr|hybrid|openai`로 선택한다. 안전한 기본값은 `local_ocr`다. `hybrid`는 OpenCV/RapidOCR을 먼저 사용하고 누락 source metadata가 있을 때만 OpenAI vision을 호출하며, 이미지 외부 전송 정책과 사용자 동의가 마련된 경우에만 활성화한다. API key가 없으면 local OCR로 fallback한다.

`SEARCH_INTENT_RESOLVER_BACKEND=heuristic`은 로컬/테스트 기본값이다. `openai`를 사용하면 `prompt_text`를 OpenAI structured output으로 해석해 metadata 보완값, hard filter, reranking weight로 정규화한다.

## 단기봉 지원

검색 서버는 다음 단기봉 정책을 지원한다.

- request, OCR, heuristic intent, OpenAI structured output 경로의 `5m`, `15m`, `30m` parsing
- 분 단위 `SAME_TIME_UNIT` grouping
- 기존 최대 `144` fixed-window 크기
- 단기봉 후보를 Binance `BTCUSDT`, `ETHUSDT`의 `SPOT`, `USD_M_FUTURES`로 제한하는 candidate guard

## 로컬 OCR 회귀 검증 범위

저장소의 로컬 이미지 회귀 테스트는 현재 다음 범위를 검증한다.

- `1h`, `4h`, `1d`가 선택된 Binance 모바일 다크 테마 차트
- 동일한 Binance 일봉 차트의 원본, 약 200 KB, 약 100 KB JPEG 압축본
- 로컬 일봉 탭과 candle-count badge를 검출하는 국내주식 모바일 차트
- symbol과 interval이 표시되지 않은 라이트 테마 데스크톱 차트에서 metadata를 임의 생성하지 않는 동작
- `9.15M`, `11.3M` 같은 거래량 축 표기를 시간 tick으로 오인하지 않는 동작

## 다음 구현 순서

1. 로컬 OCR metadata extractor의 남은 품질 확대 검증
   - 추가 Binance 외 거래소 레이아웃
   - symbol과 interval이 명시된 light-theme desktop screenshot
   - 추가 저해상도 및 강하게 잘린 screenshot
   - confidence threshold와 OpenAI fallback 기준 조정
2. OpenCV image shape extractor 고도화
   - chart 영역 crop 검출
   - 테마별 색상 threshold 보정
   - 흑백/단색 candle 대응
   - 실제 샘플 이미지 기반 품질 기준 조정
3. metadata/search intent extraction 실제 API smoke test
   - OpenAI 응답 schema 호환성 검증
   - 실제 차트 이미지와 prompt에서 confidence, uncertain field, unsupported intent 품질 확인
4. reranking score 회귀 테스트 데이터셋 추가
   - 가격 개형
   - 몸통/꼬리 구조
   - volume pattern
   - volatility
5. request stage별 logging과 elapsed time 측정
6. 운영 smoke test
   - DB OHLCV 조회
   - fixed feature table routing
   - pgvector 후보 검색

## 테스트 방향

현재 테스트는 DB 없이 아래 범위를 검증한다.

- `needs_clarification` 응답 계약
- memory fixture adapter 기반 성공 응답 계약
- multipart 이미지 endpoint의 filename metadata fallback
- DB miss 이후 image-extracted fallback
- fixed feature table 부재 응답
- candle/feature point embedding dimension과 price normalization
- source-aware reranking
- 설정 로딩
- health endpoint

추가할 테스트:

- 자연어/SearchOption resolver 단위 테스트
  - market/date/symbol hard filter
  - volume 관련 intent 파싱
  - rerank weight 조정
  - 지원하지 않는 조건 처리
- OpenAI metadata adapter 응답 parsing 단위 테스트
- 로컬 OCR metadata parser와 backend factory 단위 테스트
- OpenCV extractor 실제 이미지 fixture 테스트
- metadata confidence별 응답 테스트
- pgvector 후보 검색 SQL filter 테스트
- reranking score regression
