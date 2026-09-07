# 검색엔진 서버 내부 파이프라인

이 문서는 MVP `FIXED_WINDOW` 검색에서 FastAPI 검색엔진 서버가 이미지와 검색 옵션을 받아 내부적으로 어떤 순서와 책임으로 처리하는지 정의한다.

`MULTI_SCALE`은 MVP 구현 대상이 아니므로 이 문서에서는 구체 구현 단위로 다루지 않는다.

## 1. 입력

검색엔진 서버는 두 endpoint를 제공한다.

```text
POST /api/v1/analysis/search
- JSON 요청
- 이미 메타데이터가 정리된 내부 호출 또는 테스트에 사용

POST /api/v1/searches
- multipart 요청
- request: application/json part, AnalysisSearchRequest JSON
- image: optional image/jpeg 또는 image/png file
```

HTTP 입력 adapter는 Starlette의 표준 streaming multipart parser를 사용한다. 제한된 request stream이 `Content-Length`가 없어도 설정 image 한도와 overhead 1 MiB를 합친 전체 한도를 강제한다. file part는 parser가 spool하고 서버는 제한된 chunk로 읽는다. raw boundary split이나 과거 part-name 복구는 수행하지 않는다. api/multipart_search.py가 multipart parsing과 image 입력 검증을 소유하고 api/analysis.py에는 endpoint orchestration만 남긴다.

`request`는 정확히 하나, `image`는 최대 하나만 허용하며 unknown·duplicate part는 거절한다. `request`는 UTF-8 JSON이며 `AnalysisSearchRequest` validation을 통과해야 한다. `image` magic은 PNG 또는 JPEG여야 하고 명시된 MIME은 signature와 일치해야 하며 OCR/image feature 작업 전에 byte·pixel·한 변 제한을 확인한다.

검색 실행 로직은 자연어를 직접 사용하지 않는다. 자연어는 먼저 검색 의도 해석 단계를 거쳐 `SearchOption`, metadata 보완값, filter, reranking weight로 정규화되고, 이후 검색은 이 구조화된 설정을 기준으로 실행한다.

FastAPI application은 startup에서 검증한 설정으로 `AnalysisService` 객체 graph를 한 번 구성해 application state에 저장한다. integrated와 progressive route는 요청마다 다시 만들지 않고 repository/provider 객체와 내부 cache를 포함한 같은 instance를 재사용한다. 따라서 잘못된 backend/provider 구성은 첫 검색이 아니라 application 생성 시 실패한다.

각 흐름이 query feature, query candle source와 effective options를 준비한 뒤에는 같은 `SearchExecutionService`가 후보 조회, feature table/저장소 실패 변환, 빈 후보 처리, lazy query candle 로딩, reranking과 최종 `top_k` 절단을 담당한다. 공통 결과는 내부적으로 `not_found`를 사용한다. integrated 응답은 top-level `not_found`를 유지하고 progressive 응답은 기존 계약인 top-level `ok`, `result_set.status=not_found` 표현을 유지한다.

`AnalysisService`는 네 개의 집중된 컴포넌트로 이 흐름을 조정한다. `SearchRequestResolver`는 metadata/intent/catalog 해석, `QueryPreparationService`는 DB/image source 선택과 fallback, `SearchExecutionService`는 후보 검색과 reranking, `SearchResponseMapper`는 외부 응답 조립을 담당한다. ProgressiveContractValidator는 HTTP 경계와 domain service가 함께 사용하는 typed 불변식 위반을 반환한다. API는 version/hash 위반을 HTTP 409로 변환하고 서비스는 domain 위반을 구조화 검색 응답으로 매핑한다. integrated와 progressive 옵션은 같은 `search_options` 정책 builder를 사용한다. quote와 market type 순서는 `domain/market_policy.py` 한 곳에서 정의한다.

메타데이터 추출 전에 SearchRequestResolver가 첨부 이미지마다 LocalChartImageValidator를 실행한다. 로컬 캔들 구조가 확인되면 진행하고 그 외에는 비차트·판별 불확실을 나누지 않고 needs_clarification + image_replacement_required로 다른 이미지 첨부를 요청한다. 디코딩 실패는 기존 이미지 추출 실패 응답을 유지한다. 실행 오류는 failed로 반환한다. 요청 메타데이터나 DB 데이터가 있어도 이 픽셀 검증을 우회하지 못하며 외부 provider를 호출하지 않는다. 이미지 없는 요청은 기존 흐름을 유지한다. 검증 통과 후 이미지 특징 품질은 별도로 검사한다. 세부 응답은 API_CONTRACT_ko.md의 로컬 이미지 검증 계약을 따른다.

## 2. Chart Metadata Extraction

이미지에서 먼저 찾아야 하는 값:

```text
symbol
exchange
interval
visible_start_time
visible_end_time
chart_type
confidence
uncertain_fields
```

검색 파이프라인의 metadata extractor는 `METADATA_EXTRACTOR_BACKEND`로 선택한다. 안전한 기본값은 `local_ocr`다.

```text
local_ocr
  - request field와 filename/prompt hint를 먼저 사용
  - OpenCV로 이미지 decode/debug crop 생성
  - RapidOCR ONNX runtime으로 symbol, interval, x축 tick 텍스트 OCR
  - rule parser로 date_range 추정

hybrid
  - local_ocr 결과에 누락 필드가 있을 때만 OpenAI vision 호출
  - OPENAI_API_KEY가 없으면 local_ocr로 안전하게 동작
  - 이미지 외부 전송에 대한 서비스 정책과 사용자 동의가 마련된 경우에만 사용

openai
  - local_ocr 결과를 fallback으로 사용하고 OpenAI vision으로 누락 source metadata 보완
  - OPENAI_API_KEY 필수
```

OpenAI vision prompt는 가상화폐뿐 아니라 주식, ETF, 지수, 원자재, 외환 원본 차트를 지원하며, 원본 종목명과 자산군을 가상화폐 symbol로 변환하지 않는다.

로컬 OCR 원칙:

```text
request/UI 구조화 값과 prompt/filename hint를 먼저 신뢰한다.
이미지에서 읽어야 하는 필드가 남아 있으면 local OCR로 보완한다.
필수 metadata가 부족해도 이미지 형상 추출이 가능하면 image_extracted 검색을 진행한다.
```

서버 구현:

```text
ChartMetadataExtractor
  - LocalChartMetadataExtractor의 fallback extractor
  - request field > filename/prompt hint 순서로 보완

OpenAIChartMetadataExtractor
  - hybrid/openai backend에서 원본 종목명, 자산군, interval, 날짜 범위를 보완

LocalChartMetadataExtractor
  - 모든 metadata backend의 로컬 우선 단계
  - request field > filename/prompt hint > OCR 결과 순서로 보완
  - x축 tick 위치를 선형 보간해 visible date range 추정
```

이미지가 없거나 선택한 검색 범위가 누락 metadata를 실제로 요구할 때만 `needs_clarification`을 반환한다.

```text
missing_fields:
- symbol
- interval
- date_range
```

## 3. Natural Language Search Intent Resolution

차트 metadata extraction 이후, missing field 판단과 DB 조회 전에 자연어 검색 의도를 해석한다.

입력:

```text
prompt_text
UI/search settings
Spring API context
chart metadata extraction 결과
```

출력:

```text
metadata_overrides
  symbol
  interval
  date_range

filters
  market_types
  timeframe_mode
  symbol_mode
  asset_scope
  instrument_type_scope
  product_form_scope
  exclude_symbols
  start_time_from
  end_time_to
  min_avg_quote_volume
  min_max_quote_volume
  min_total_quote_volume
  min_volume_spike_ratio

rerank_weights
  price_shape
  candle_shape
  wick
  volume_pattern
  volatility

unsupported_conditions
confidence
```

서버 구현:

```text
HeuristicSearchIntentResolver
  - 기본값
  - 자연어 전체 이해기가 아니라 명시적인 symbol/interval/market/exclude/weight hint만 보조 추출

OpenAISearchIntentResolver
  - SEARCH_INTENT_RESOLVER_BACKEND=openai일 때 사용
  - prompt_text와 현재 metadata/search_options를 OpenAI Responses API로 전송
  - strict JSON schema output을 검증한 뒤 허용된 SearchOption 값만 병합
```

병합 우선순위:

```text
명시 request/UI 값
-> 자연어 의도 해석 결과
-> 서버 기본값
```

OpenAI 응답은 검색 실행에 직접 사용하지 않는다. 서버가 허용하는 schema와 enum, range를 통과한 값만 `AnalysisSearchRequest.search_options`와 metadata에 반영한다.

confidence가 낮으면 해석 결과를 적용하지 않고 `low_search_intent_confidence` warning을 반환한다. 지원하지 않는 조건은 `unsupported_search_intent` warning으로 남긴다. OpenAI 호출 실패는 기존 heuristic 결과를 유지하고 `search_intent_interpretation_failed` warning을 추가한다.

### 계정 등급별 자연어 정책

모든 검색 요청의 최상위에 `account_tier: "FREE" | "PAID"`를 받는다. `/searches`와 `/searches/input-pattern`의 multipart `request` JSON, `/analysis/search`와 `/searches/results`의 JSON body에 동일하게 적용한다. 누락은 `FREE`이며 명시적 null, 소문자, 그 외 값은 요청 검증에서 거절한다. 등급은 신뢰하는 Spring 요청 처리에서 전달하며 prompt, 공급자 출력, 검색 옵션에서 추론하거나 변경하지 않는다.

`FREE`는 OpenAI adapter가 설정되어 있어도 metadata와 의도 해석을 로컬에서만 처리한다. 기본 로컬 표현 범위를 벗어난 문구에는 `account_tier_restricted` 경고 하나와 “무료 계정에서는 복잡한 자연어 검색 조건을 이용할 수 없어 해당 조건은 검색에 반영되지 않았습니다.”를 반환한다. 이 경고로 검색을 중단하지 않으며 필수 입력이 있으면 일반 차트 모양 검색 결과를 반환한다. 단순 metadata 힌트는 사용하지만 복잡한 문구가 섞인 prompt로 요청된 필터나 가중치를 변경하지 않는다. 명시적인 `search_options`는 유지한다.

`PAID`는 설정된 외부 AI와 고급 해석 사용을 허용한다. 호출을 강제하거나 비활성화된 backend를 켜지는 않는다. 로컬 backend만 사용 중이면 처리하지 못한 조건에 기능 비활성 안내와 `search_intent_interpretation_failed`를 반환한다. 공급자 실패와 낮은 신뢰도는 각각의 경고 코드로 구분한다. 고급 해석에 성공하면 임시 로컬 경고를 대체한다. 실행 스키마로 표현할 수 없는 조건은 여전히 `unsupported_search_intent`로 알리며 유료 권한만으로 임의의 지표·순서 필터가 생기지는 않는다. 정성적 문구의 임계값이나 미지원 위치 조건을 추측해서 적용하지 않는다.

로컬 표현 검사는 의미 이해가 아닌 결정적 규칙이다. 등록되지 않은 단순 표현에도 제한 경고가 발생할 수 있고, 등록된 단어의 조합은 감지에서 누락될 수 있다. 심볼, 봉크기, 유효한 ISO 날짜 쌍, 기존 시장·제외·모양 강조 힌트와 일반 검색 요청 표현을 처리한다.

통합 응답과 `/input-pattern`에서 입력 경고를 반환한다. Spring은 이를 checkpoint와 함께 저장해 최종 결과와 재조회까지 유지한다. `/results`는 원문을 받지 않아 입력 경고를 재생성하지 않는다. 응답 DTO, `search_context`, effective options hash 계산식은 유지하며 계정 등급은 검색 옵션에 포함하지 않는다.

### Progressive 등급 고정

각 progressive 단계의 실행이나 캐시 응답 재사용 전에 검색 전용 Redis에서 `request_id`와 접수 등급을 원자적으로 고정·검사한다. 초기 기록은 `/input-pattern`만 만들 수 있다. 프로세스와 단계 사이에서 공유하며 prompt나 옵션 변경으로 승급할 수 없다. 요청 payload hash는 정규화된 최상위 등급을 포함하므로 누락과 명시적 FREE는 동일하다.

등급 불일치는 공급자 호출·검색·캐시 재사용 전에 HTTP 409 `ACCOUNT_TIER_MISMATCH`를 반환한다. `/results`에서 기록이 없거나 만료되면 HTTP 409 `ACCOUNT_TIER_CONTEXT_MISSING`, 기록 손상이나 Redis 장애는 HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`을 반환한다. 결과 요청의 값으로 누락된 기록을 다시 만들지 않는다. 기록이 없으면 새 논리 요청으로 입력 단계를 다시 시작한다. prompt 수정이나 접수 등급 변경도 새 요청 ID를 사용한다.

기록 TTL은 완료 응답 TTL과 진행 중 TTL의 합이며 동일 등급 검사 시 갱신한다. 사용자·계정·결제 상태는 저장하지 않는다. 계산용 checkpoint는 자체 완결성을 유지하고, 권한 일관성 확인에는 이 Redis 기록이 추가로 필요하다. 실행 버전 `account-policy-v1`로 이전 응답 캐시를 격리한다. Spring이 필드를 보내기 전에 검색서버의 수신 지원을 배포한다. 전환 시 진행 중 검색을 마치고, 등급 기록이 없는 이전 checkpoint는 새 입력 단계 요청으로 다시 만든다.

## 4. Query Source Resolution

metadata가 충분하면 DB 원본 OHLCV를 먼저 조회한다. 조회에는 catalog에서 확정한 `symbol + exchange + market_type`이 모두 필요하며 symbol-only 우선순위로 다른 시장을 대체하지 않는다.

```text
symbol + exchange + market_type + interval + visible_start_time + visible_end_time
-> MarketDataRepository.get_candles()
```

조회 결과가 있으면:

```text
query_source = db_ohlcv
query_candles = DB candles
```

조회 결과가 없으면:

```text
query_source = image_extracted
warning = db_ohlcv_not_found
warning = image_extracted_fallback
```

이때 OpenCV 기반 image shape extractor를 실행한다. fallback은 절대 OHLC 가격을 조작하지 않고 normalized 구조 feature를 만든다.


local OCR 후처리 또는 OpenCV shape heuristic의 예상 밖 실패는 public extraction 경계에서 안전한 고정 warning으로 변환한다. 구조화 로그에는 request ID, failure stage, exception type과 elapsed time을 기록하고 raw exception 문구는 API 응답에 넣지 않는다.
OpenCV는 optional dependency다. 설치되지 않은 환경에서는 normalized shape extractor가 고정 failure warning을 반환하고 query preparation은 `missing_fields=["image"]`와 함께 `needs_clarification`을 반환한다. 절대 OHLC image adapter는 시도하지 않는다.

## 5. Image Fallback Shape Extraction

OpenCV extractor의 목표는 원본 DB candle을 대체하는 가격 데이터 생성이 아니라, embedding에 필요한 normalized 구조를 복원하는 것이다.

반환 단위:

```text
CandleFeaturePoint
- price_level
- signed_body_ratio
- upper_wick_ratio
- lower_wick_ratio
- volume_ratio(optional)
```

품질 정보:

- chart_region_method
- chart_region_confidence
- chart_region_fallback_used
```text
ImageExtractionQuality
- chart_region_detected
- candle_count_estimate
- body_detection_ratio
- wick_detection_ratio
- quality_score
```

shape point를 만들지 못하면 전체 image fallback은 후보 검색 전에 중단하고 `needs_clarification`, `missing_fields=["image"]`, `image_candle_extraction_failed`, `이미지로부터 차트 특징을 추출하지 못했습니다. 이미지를 다시 첨부해 주세요.`를 반환한다. 보간 후 target point 수가 모두 채워졌더라도 직접 검출 coverage가 낮으면 낮은 품질로 판정한다. shape `quality_score`가 `0.35` 미만이면 전체 검색과 최근 tail patch에 사용하지 않는다. 이 저품질 경로는 같은 clarification 상태와 `low_image_quality`, `이미지 품질이 저조합니다. 다른 이미지를 선택해 주세요.`를 반환한다. 저품질 tail patch는 건너뛰고 사용 가능한 DB 원본은 그대로 유지한다.

`ChartRegionDetector`는 candle 추출 전에 가격 panel 경계를 결정한다. 세로형 모바일 화면에서는 반복되는 긴 세로 grid line을 먼저 사용하고 colored foreground를 두 번째 초기 탐지 방식으로 사용하며, 둘 다 실패할 때만 `layout_fallback`으로 초기 후보를 만든다. 그 후보 안에서 정리된 candle 색상 mask의 행별 활성도를 검사해 위쪽 가격 근거와 아래쪽 거래량 근거 사이에 충분히 긴 비활성 간격이 있는지 찾는다. 간격을 찾으면 그 위치에서 경계를 자르고 `price_volume_split`으로 기록하며, 없으면 초기 경계를 유지한다. `chart_region_detected`는 근거 기반 탐지가 성공했을 때만 true이고, `chart_region_fallback_used`는 정제되지 않은 layout 추정을 별도로 기록한다. fallback도 직접 candle 근거가 동일한 품질 임계값을 통과하면 사용할 수 있다. 이 단계에서 거래량 panel을 분리해 거래량 막대가 가짜 저점 candle로 해석되는 것을 방지한다.

`ImageShapeExtractor`는 검출된 가격 panel 안에서 candle 색상 mask를 target window bin으로 나눠 normalized 구조 point를 만든다. chart 상단 지표 범례 band, 가로 overlay, 우측 가격축을 제거한다. 몸통 행은 candle의 최대 행 밀도에 가까운 폭을 가져야 하므로 길고 더 얇은 꼬리가 몸통에 흡수되지 않으며, 정규화한 wick ratio가 검색 특징으로 유지된다. 가격/거래량 분리형 모바일 차트에서 chart 높이 기준으로 큰 vertical 후보가 있으면 길고 가는 overlay 색상보다 굵은 몸통 근거가 있는 candle 색상을 선택한다. 큰 vertical candle은 target bin 평균으로 희석하지 않고 그대로 보존한다. 144 point 출력에서도 전체 높이의 가는 선과 인접 몸통을 구분할 수 있도록 몸통 판별 범위를 추정 candle slot의 충분한 폭으로 유지한다. 같은 윗꼬리 또는 아랫꼬리를 바로 옆 sample이 전체 몸통으로 중복 해석하면 방향별 판정을 대칭적으로 적용해 중복 몸통을 제거하고 인접 sample의 지배적인 꼬리 근거를 유지한다. monochrome fallback에서는 같은 x 위치에 세로로 반복되는 고밀도 사각형 UI를 floating control로 판단해 제외한다. 빈 bin은 주변 feature point로 보간하되, 품질 점수는 최종 point 수가 아니라 직접 검출된 bin 비율, wick 증거 비율, chart region confidence, 출력 coverage를 함께 사용한다. contour 기반 candle 분리는 보조 fallback으로 유지한다.

최초 요청은 `search_options.window_size`를 받지 않는다. image fallback은 항상 다음 차트 근거에서 candle 수를 먼저 결정한 뒤 내부 fixed-window 크기를 선택한다.

1. 차트 우측 상단의 독립된 candle-count 숫자 badge OCR. 작고 정사각형에 가까운 가격축 또는 현재 candle 표시는 제외한다
2. 가격 panel의 세로 경계 에너지에서 얻은 x축 반복 주기
3. interval과 date range에서 계산한 calendar 또는 평일 candle 수
4. 색상·monochrome 연결요소 기반 pixel 후보 수

badge 값은 날짜 범위와 모순되지 않을 때 최우선으로 사용한다. badge가 없으면 x축 주기와 시간 범위 추정치를 결합한다. 시간 근거가 없는 가격/거래량 분리형 모바일 차트에서는 충분한 수의 candle run이 차트의 유의미한 폭을 덮고 중심 간격이 일관될 때만 검출 중심 사이 거리의 중앙값을 우선 물리 pitch로 사용한다. 몸통 폭은 candle pitch로 간주하지 않으며 중심 간격을 구할 수 없을 때만 낮은 신뢰도의 fallback 근거로 유지한다. 고주파 spectral 후보와 좌우 경계 쌍 후보는 이 물리 추정치의 신뢰도까지 반영해 점수화하므로 약한 몸통 폭 근거가 더 강한 주기 근거를 덮어쓰지 않는다. 따라서 fixture 전용 숫자를 넣지 않으면서 합쳐진 연결요소 수가 인위적인 상한이 되는 것을 막는다. 물리적 추정이 없거나 가까운 주기 근거가 없을 때만 연결요소 수를 하한으로 둔 bounded periodic fallback을 사용한다. 작은 candle이 서로 붙어 연결요소 수가 현저히 작아진 경우에는 연결요소 추정치를 폐기한다. 최종 candle 수는 지원 fixed-window 크기인 `12, 24, 48, 72, 96, 120, 144` 중 가장 가까운 값으로 매핑한다. 단순 이미지 확대는 정보량을 늘리지 않으므로 기본 경로에서 사용하지 않는다.

모든 candle 수 근거가 없거나 신뢰할 수 없으면 extractor는 48개 window를 probe하거나 기본값으로 사용하지 않는다. shape 전략과 후보 검색 전에 중단하고 위의 이미지 특징 추출 실패 계약을 반환한다.

추가 운영 보강 항목은 증권사별 panel layout 및 candle 색상 threshold 회귀 fixture 확장이다.

## 6. Local OCR Metadata Smoke Test

개발, vision, OCR extra가 포함된 잠금 기반 로컬 개발 환경을 준비한다.

```powershell
uv sync --frozen --extra dev --extra vision --extra ocr
```

이미지 파일 하나로 smoke test를 실행한다.

```powershell
uv run --frozen python scripts\local_metadata_smoke.py testImg\testImg1.jpg
```

`testImg/testImg1.jpg` 기준 검증 결과:

```text
symbol: GUAUSDT
interval: 1d
date_range: 2026-04-12 09:00 ~ 2026-06-21 09:00 Asia/Seoul
confidence: 0.839
visible_time_ticks:
  - 4-12 09:00
  - 2026-05-1009:00
  - 2026-06-0709:00
```

자동 로컬 이미지 회귀 테스트는 Binance 모바일 `1h`, `4h`, `1d` 선택 상태, JPEG 압축본, 국내주식 차트, metadata가 표시되지 않은 라이트 테마 데스크톱 차트를 추가로 검증한다. 시간축 parser는 먼저 숫자로만 구성된 날짜·시간 문법과 실제로 유효한 월·일·시간 값만 후보로 허용하고, 실제 timestamp로 해석되는 후보 수가 많은 행을 선택한다. 따라서 지표 범례뿐 아니라 가격처럼 보이는 소수 행이 실제 날짜 tick 행보다 후보가 많아도 시간축으로 선택되지 않는다.

endpoint smoke:

```powershell
uv run --frozen python scripts\search_endpoint_smoke.py testImg\testImg1.jpg --repository-backend auto --metadata-backend local_ocr --intent-backend heuristic --top-k 3
```

이 smoke는 OpenAI 호출 없이 `query.symbol=GUAUSDT`, `query.interval=1d`, `query.range_start=2026-04-12T09:00:00+09:00`, `query.range_end=2026-06-21T09:00:00+09:00`로 파이프라인에 진입하는지 확인한다.

로컬 OCR의 종합 confidence는 symbol, interval, 시간 tick, date range를 합친 진단용 요약값으로 유지한다. 필드 채택은 독립적으로 판단한다. 직접 읽은 interval은 일치하는 OCR/visual 후보의 confidence를 사용한다. 날짜 범위 길이와 candle 수로 interval을 추론한 경우 기간 오차·시간 tick confidence로 계산한 적합도 confidence를 로컬 결과에 기록하며, adapter는 존재하지 않는 OCR interval 후보를 찾는 대신 이 명시적 confidence를 평가한다. 추정 date range는 여전히 충분히 신뢰할 수 있는 시간 tick이 최소 두 개 있어야 한다. 종합 점수가 낮으면 `low_metadata_confidence` warning을 추가하지만 자체 근거가 임계값을 넘은 다른 필드까지 폐기하지 않는다. hybrid mode는 여전히 누락된 필드만 OpenAI backend로 보낸다.

로컬 OCR 서브시스템은 `chart_metadata_ocr.py`에 orchestration만 두고 공용 OCR 타입, 후보 파싱, 모바일 layout 인식, 시간축 추론, confidence 계산, debug 이미지 출력을 각각 전용 feature 모듈로 분리한다. 모듈 간 seam은 각 소유 모듈이 __all__로 선언한 public 이름을 사용하며 테스트도 facade의 우연한 재노출이 아니라 실제 소유 모듈을 직접 import한다. Debug artifact는 best-effort이므로 디렉터리나 이미지 쓰기 실패를 로그로 남기되 metadata 추출 결과에는 영향을 주지 않는다. 모듈 사이에서 규칙을 이동할 때 parser와 실제 이미지 회귀 fixture의 동작을 유지해야 한다.

## 7. OpenAI Metadata Smoke Test

OpenAI metadata extraction만 단독으로 확인하려면 아래 환경값을 `.env`에 넣는다.

```text
METADATA_EXTRACTOR_BACKEND=openai
OPENAI_API_KEY=...
OPENAI_METADATA_MODEL=gpt-5.5
OPENAI_REQUEST_TIMEOUT_SECONDS=20
```

이미지 파일 하나로 smoke test를 실행한다.

```powershell
.venv\Scripts\python.exe scripts\openai_metadata_smoke.py C:\path\to\chart.png
```

출력에는 아래 값이 포함된다.

```text
symbol
exchange
interval
date_range
chart_type
confidence
uncertain_fields
visible_time_ticks
date_range_is_inferred
date_range_inference_reason
missing_fields
warnings
```

`symbol + interval + date_range`가 모두 있고 원본 종목이 지원되는 가상화폐이면 DB OHLCV 조회 단계로 넘어간다. 메타데이터가 일부 누락됐거나 원본이 주식 등 외부 자산이어도 이미지 형상 추출에 성공하면 `query_source=image_extracted`로 검색을 계속한다. 외부 catalog의 nullable `exchange`, `market_type`은 Binance로 강제 변환하지 않고 미확정 상태로 유지하며, 심볼에서 지원되는 가상화폐 identity를 확인할 수 있을 때만 Binance fallback을 사용한다. 이미지가 없거나, 검색 범위가 `SAME_SYMBOL_ONLY`, `EXACT_TIMEFRAME`, `SAME_TIME_UNIT`처럼 누락 필드를 실제로 필요로 할 때만 `needs_clarification`을 반환한다.

날짜 구간은 예외적으로 추정값을 허용한다. 이미지에서 봉 interval과 하나 이상의 x축 날짜 tick을 확인할 수 있고, 보이는 candle spacing/count로 좌우 구간을 합리적으로 복원할 수 있으면 `visible_start_time`, `visible_end_time`을 대략 추정한다. 이 경우 `date_range_is_inferred=true`와 `date_range_inference_reason`을 함께 반환한다.

한국 모바일 주식 차트의 `일`/`주` 선택 탭은 각각 `1d`/`1w`로 해석한다. 날짜축의 `YY/MM/DD`, `MM/DD` 형식을 지원하고, 월 순서가 12월에서 1월로 바뀌는 지점에서 연도를 증가시킨다. 고점·저점 주석 날짜가 날짜축으로 섞이지 않도록 동일한 하단 행에 모인 tick만 사용한다.

원본 차트 정보는 `input_pattern.sourceChart`와 `search_context.sourceChart`에 보존한다. `sourceChart`에는 `assetClass`, `instrumentName`, `symbol`, `exchange`, `interval`, `dateRange`, `instrumentType`, `chartType`, `confidence`, `visibleTimeTicks`, `dateRangeIsInferred`가 포함된다. 원본 차트의 symbol과 검색 후보 symbol은 서로 다른 개념이며, 기본 `ANY_SYMBOL` 검색에서 원본 symbol 누락은 차단 사유가 아니다.

차트 이미지에 timezone이 명시되지 않으면 기본 timezone은 `OPENAI_METADATA_TIMEZONE`을 사용한다. 기본값은 `Asia/Seoul`이다. Binance 모바일 앱처럼 날짜축이 `09:00`으로 표시되는 daily candle은 이 기본 timezone을 기준으로 해석한다.

## 8. DB OHLCV Coverage Policy

DB 조회 결과가 일부라도 있다고 무조건 `db_ohlcv` source로 사용하지 않는다. 요청 구간 대비 DB candle coverage를 검사한다.

환경값:

```text
DB_MIN_COVERAGE_RATIO=0.7
DB_START_TOLERANCE_INTERVALS=2
```

정책:

```text
DB coverage가 설정된 최소값 이상이고 마지막 tail 구간이 비어 있음
-> db_ohlcv_recent_lag warning 추가
-> OpenCV image shape extractor로 누락 꼬리 candle 구조 추출
-> DB candle feature point 뒤에 image tail point를 붙여 query embedding 생성
-> query_source = db_ohlcv_with_image_tail
-> image_tail_patched warning 추가

tail 보강이 실패함
-> image_tail_patch_failed warning
-> query_source = db_ohlcv_with_image_tail
-> not_found 반환
-> 전체 image_extracted fallback으로 우회하지 않음

DB coverage가 설정된 최소값 미만이거나 시작 구간 허용 범위를 벗어남
-> db_ohlcv_partial_coverage warning
-> image_extracted fallback 시도

DB candle이 아예 없음
-> db_ohlcv_not_found warning
-> image_extracted fallback 시도
```

운영에서는 수집 지연으로 DB가 제출된 차트보다 뒤처질 수 있다. DB coverage가 설정된 최소값 이상이면 별도의 tail 길이 제한을 적용하지 않고, 사용자가 보낸 이미지에서 누락 tail 구조를 추출해 DB 기반 query feature 뒤에 붙인다.

접합 과정에서는 DB에서 만든 모든 feature point를 변경하지 않고 그대로 유지한다. 누락 tail이 `N`개면 이미지 추출 결과에는 누락 구간 직전 point 1개와 누락된 `N`개 point가 있어야 한다. 직전 image point를 마지막 DB point에 맞춘 뒤, image 가격 범위를 DB 가격 범위로 scale하여 각 누락 image point가 직전 point에서 움직인 가격 차이를 보존한다. DB 뒤에는 누락된 `N`개 point만 추가한다. 따라서 DB 구간은 authoritative data로 그대로 남고 첫 누락 구간의 상승·하락과 이후 image tail 움직임도 유지된다. 두 가격 범위 중 하나가 flat이면 추가 point의 가격은 마지막 DB 가격에 고정하되 추출된 body, wick, volume ratio는 보존한다.

`QueryPreparationService`는 얇은 coordinator다. `QuerySourceResolver`가 DB 조회, coverage, source 선택과 image shape 획득을 담당하고 `QueryFeatureAssembler`가 tail 정렬, feature 생성, 표시 projection과 extraction confidence를 담당한다. 두 계층은 내부 preparation data 또는 `PreparationFailure`만 반환하고 외부 API 응답은 `SearchResponseMapper`만 생성한다. 확정한 projection은 prepared query에 저장한다. 순수 DB와 hybrid의 DB 구간은 실제 OHLC의 절대 꼬리 확장을 사용한다. 보이는 몸통 가격 범위가 평평하면 전부 `0.5`인 선을 반환하지 않고 전체 OHLC high/low 범위를 정규화 span으로 사용한다. 비율만으로 꼬리를 승격하는 정책은 hybrid의 image tail 또는 전체 image fallback에만 적용한다. `extractionConfidence`도 이 단계에서 확정한다. 순수 DB는 `1.0`, hybrid는 DB candle 수와 image tail 품질의 가중값, image fallback은 image shape 품질을 사용한다. Response mapper는 이 값들을 외부 schema로 변환만 한다. Resolver와 assembler 동작은 공개 resolve()와 assemble() 계약으로 테스트하고 coordinator는 두 dependency를 private 상태로 유지한다.

이 보강은 거래소 API 즉시 호출로 처리하지 않는다. 요청량이 커지면 외부 API rate limit과 비용 문제가 커지기 때문이다. 거래소 API 기반 backfill은 별도 배치/수집 계층에서 다루고, 검색엔진 요청 경로에서는 이미지 기반 꼬리 보강을 우선한다.

반대로 테스트 DB처럼 5~6월 전체가 비어 있는 경우는 단순 최근 지연이 아니므로 DB source로 사용하지 않고 전체 image fallback으로 내려간다.

## 9. Fixed Window Feature 생성

DB OHLCV source:

```text
Candle
-> candle_feature_points()
-> build_feature_point_window_feature()
```

Image extracted source:

```text
ImageShapeExtractor.extract_shape_points()
-> build_feature_point_window_feature()
```

MVP embedding v1은 candle당 4개 값을 사용한다.

```text
price_level
signed_body_ratio
upper_wick_ratio
lower_wick_ratio
```

지원 window size:

```text
12
24
48
72
96
120
144
```

단기봉 `5m`, `15m`, `30m` 후보 corpus는 Binance `BTCUSDT`, `ETHUSDT`의 `SPOT`, `USD_M_FUTURES` listing으로 제한한다.

## 10. 1차 후보 검색

`fixed_window`에서는 window size별 table을 분리한다.

```text
window_size 12 -> chart_window_feature_fixed_12
window_size 24 -> chart_window_feature_fixed_24
window_size 48 -> chart_window_feature_fixed_48
window_size 72 -> chart_window_feature_fixed_72
window_size 96 -> chart_window_feature_fixed_96
window_size 120 -> chart_window_feature_fixed_120
window_size 144 -> chart_window_feature_fixed_144
```

검색은 pgvector L2 distance를 기본으로 한다.

```sql
embedding <-> query_embedding
```

feature table이 아직 없으면 서버는 실패로 터뜨리지 않고 `not_found`와 `feature_table_not_found` warning을 반환한다.

Feature row는 결정적인 ranking page 단위로 조회한다. 정확히 `window_size`개의 연속된 DB candle을 가진 후보만 `top_k * 10` 유효 후보 목표값에 포함한다. 불완전한 window를 제외하면 목표값을 채우거나 ranking feature row가 소진될 때까지 다음 page를 계속 조회한다.

현재 지원하는 metadata filter:

```text
exclude_symbols
market_types
timeframe_mode
symbol_mode
asset_scope
instrument_type_scope
product_form_scope
start_time_from
end_time_to
min_avg_quote_volume
min_max_quote_volume
min_total_quote_volume
min_volume_spike_ratio
```

거래량/거래대금 hard filter는 feature table metadata column을 기준으로 1차 후보 검색에서 적용한다. `quote_volume`은 market quote asset 기준이다. 거래량의 시간적 모양 유사도는 2차 reranking의 `volume_pattern`에서 반영한다.

검색 범위 filter는 후보군 축소 조건으로 적용한다.

```text
symbol_mode = SAME_SYMBOL_ONLY
-> query symbol과 같은 symbol만 검색

timeframe_mode = EXACT_TIMEFRAME
-> query interval과 같은 interval만 검색

timeframe_mode = SAME_TIME_UNIT
-> query interval과 같은 시간 단위만 검색

asset_scope = SAME_ASSET_CLASS
-> query 자산군과 같은 자산군만 검색

instrument_type_scope = SAME_INSTRUMENT_TYPE
-> common_stock, spot_pair 같은 정확한 상품 유형이 동일한 후보만 검색

product_form_scope = SAME_PRODUCT_FORM
-> 현물성(cash)/파생(derivative) 상위 분류가 동일한 후보만 검색
```

선택한 scope가 요구하는 query metadata가 없으면 전체 검색으로 넓히지 않고 `needs_clarification`을 반환한다. 기본 `ANY_*` scope에서는 이 규칙을 적용하지 않는다. 자산군, 정확한 상품 유형, 현물·파생 product form은 서로 독립된 필터다.

integrated 검색과 progressive `/input-pattern`의 필수 scope 검증은 metadata, intent, catalog 해석 직후이면서 DB candle 조회와 이미지 feature 추출 전에 수행한다. 이미지·prompt·파일명·catalog가 필수 값을 채울 수 있으므로 metadata 해석은 먼저 유지한다. progressive `/results`는 저장된 scope를 feature 복원과 검색 실행 전에 검증한다.

## 11. 2차 Reranking

후보별 원본 candle을 조회해 reranking한다.

기본 score component:

```text
price_shape
candle_shape
wick
volume_pattern
volatility
```

`db_ohlcv` query source:

```text
price_shape + candle_shape + wick + volume_pattern + volatility
```

`image_extracted` query source:

```text
price_shape + candle_shape + wick
```

`db_ohlcv_with_image_tail` query source:

```text
DB OHLCV로 만든 feature + 이미지에서 추출한 최근 꼬리 구조
price_shape + candle_shape + wick
```

이미지 fallback 또는 이미지 꼬리 보강에서는 거래량/변동성을 끝까지 신뢰할 수 없으므로 `volume_pattern`과 `volatility` weight를 0으로 둔다.

## 12. 응답

정상 응답:

```text
status = ok
search_profile = fixed_window
query_source = db_ohlcv | db_ohlcv_with_image_tail | image_extracted
query = QuerySummary
results = ranked SearchResult[]
```

벡터 데이터가 아직 없는 경우:

```text
status = not_found
warning = feature_table_not_found
```

이미지 fallback도 실패한 경우:

```text
status = not_found
query_source = image_extracted
warning = image_candle_extraction_failed
```

최근 tail patch 실패:

```text
status = not_found
query_source = db_ohlcv_with_image_tail
warning = image_tail_patch_failed
```


## 13. 파이프라인 관측

모니터링 활성화 시 요청 문맥으로 실제 검색 상태와 단계 시간을 기록하며 검색·체크포인트 응답이나
재시도 실행 소유권을 바꾸지 않는다. HTTP 시도는 캐시 재사용을 포함하고 실제 서비스가 실행될 때만
검색 실행 카운터가 증가한다. 중첩 단계 시간은 합산하지 않는다. 단계 성공은 경계 밖으로 예외가 나오지
않았다는 뜻이며 처리된 도메인 실패는 검색 상태와 경고 코드 지표에 나타난다.
메트릭 의미, 안전한 JSON 필드, 프로세스 제한과 공통 스택 연결은 [모니터링 설정](../monitoring/CONFIGURATION_ko.md), [메인서버 연동](../monitoring/MAIN_SERVER_INTEGRATION_ko.md)를 참고한다.
