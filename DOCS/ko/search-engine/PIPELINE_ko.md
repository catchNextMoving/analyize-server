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
- request: JSON string
- image: optional image file
```

검색 로직은 자연어를 직접 해석하지 않는다. 항상 `SearchOption`으로 정리된 설정을 기준으로 실행한다.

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

운영 metadata extractor는 OpenAI Responses API의 image input과 structured output을 사용한다.

프롬프트 원칙:

```text
이 이미지는 암호화폐 차트 캡처다.
이미지에서 symbol, exchange, interval, visible_start_time, visible_end_time,
chart_type, confidence, uncertain_fields를 추출한다.
모르면 추측하지 말고 null로 반환한다.
반드시 JSON schema에 맞게 반환한다.
```

서버 구현:

```text
ChartMetadataExtractor
  - 기본 heuristic extractor
  - request field > filename/prompt hint 순서로 보완

OpenAIChartMetadataExtractor
  - METADATA_EXTRACTOR_BACKEND=openai일 때 사용
  - image_bytes를 data URL로 변환
  - JSON schema strict output으로 metadata parsing
```

메타데이터가 부족하면 검색을 진행하지 않고 `needs_clarification`을 반환한다.

```text
missing_fields:
- symbol
- interval
- date_range
```

## 3. Query Source Resolution

metadata가 충분하면 DB 원본 OHLCV를 먼저 조회한다.

```text
symbol + interval + visible_start_time + visible_end_time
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

OpenCV는 optional dependency다. 설치되지 않은 환경에서는 extractor가 실패 warning을 반환하고, 서버는 기존 candle fallback adapter 또는 `not_found` 응답으로 내려간다.

## 4. Image Fallback Shape Extraction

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

```text
ImageExtractionQuality
- chart_region_detected
- candle_count_estimate
- body_detection_ratio
- wick_detection_ratio
- quality_score
```

품질 기준 미달 또는 포인트가 없으면 `image_candle_extraction_failed`로 종료한다.

현재 1차 구현은 초록/빨강 candle 색상 mask로 body와 wick 후보를 찾는다. 실제 운영 품질을 위해서는 chart 영역 crop, 테마별 색상 threshold, 흑백 candle 대응을 추가로 보강해야 한다.

## 5. Fixed Window Feature 생성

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
96
```

## 6. 1차 후보 검색

`fixed_window`에서는 window size별 table을 분리한다.

```text
window_size 12 -> chart_window_feature_fixed_12
window_size 24 -> chart_window_feature_fixed_24
window_size 48 -> chart_window_feature_fixed_48
window_size 96 -> chart_window_feature_fixed_96
```

검색은 pgvector L2 distance를 기본으로 한다.

```sql
embedding <-> query_embedding
```

feature table이 아직 없으면 서버는 실패로 터뜨리지 않고 `not_found`와 `feature_table_not_found` warning을 반환한다.

현재 지원하는 metadata filter:

```text
exclude_symbols
market_types
start_time_from
end_time_to
min_quote_volume        # max_quote_volume 기준
min_avg_quote_volume
min_total_quote_volume
```

## 7. 2차 Reranking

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

이미지 fallback에서는 거래량/변동성을 신뢰할 수 없으므로 `volume_pattern`과 `volatility` weight를 0으로 둔다.

## 8. 응답

정상 응답:

```text
status = ok
search_profile = fixed_window
query_source = db_ohlcv | image_extracted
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
