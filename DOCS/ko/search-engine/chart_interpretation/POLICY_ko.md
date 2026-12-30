# 차트 해석 정책

[문서 안내](../INDEX_ko.md) · [전체 처리 흐름](../PIPELINE_ko.md)

## 이미지 검증 근거

로컬 구조 검출기는 몸통과 중앙 꼬리가 반복되는 배치 또는 검출된 차트 영역의 조밀한 두 색상 세로 캔들 근거를 검사한다. 캔들 근거가 충분하지 않은 이미지는 모두 같은 이미지 교체 응답으로 처리하며 ‘차트 아님’과 ‘판별 불확실’을 따로 분류하지 않는다. 색상·압축·겹침·매우 가는 캔들 때문에 이미지 교체가 필요할 수도 있다. 합성 테스트와 로컬 차트 자료만으로 운영 전체 정확도를 보장하지 않는다. 이미지 검증에는 OpenCV가 필요하며 긴 변 2400픽셀과 후보 수 제한으로 처리량을 제한한다. 검증 시간은 `image_validation` 단계로 기록한다.

확대된 컬러 차트는 `sparse_candles.py`의 추가 구조 검출 경로를 사용한다. 주된 몸통 색상과 인접한 보조선 색상을 분리하고, 좌우 경계가 같은 몸통 조각을 묶은 뒤 중앙 꼬리 픽셀을 확인한다. 몸통 높이가 폭보다 커야 한다는 조건을 강제하거나 긴 세로 캔들을 삭제하지 않는다. 가늘고 채도가 낮은 꼬리는 이미 확인한 몸통 바로 옆에서만 검사한다. 여전히 서로 다른 몸통·꼬리 쌍을 최소 8개 직접 관측해야 하며, 폭과 간격이 일관된 배치가 추정 슬롯의 절반 이상과 유의미한 가로·세로 범위를 덮어야 한다. 형상 품질 점수나 보간된 출력만으로 검증을 통과시키지 않는다. 이 경로에도 연결요소와 후보 수 상한을 적용한다.

같은 관측 배치를 확대 차트의 pixel/주기 기반 캔들 수와 실제 좌우 끝점 추정에 사용한다. 조밀한 차트와 단색 차트는 기존 검출 근거를 유지한다. 세로 이미지에서 색상 기반 영역이 짧은 캔들을 누락하면 가격·거래량 분리 후의 더 넓은 layout 후보와 비교한다. 넓은 후보에서 별도로 검증된 캔들 배치가 확인되고 직접 관측한 캔들이 유의미하게 더 많을 때만 이를 선택한다. 거래량 분리가 적용됐으면 `price_volume_split`을 유지하고, 그렇지 않으면 `sparse_candle_panel`로 기록한다.

## Chart Metadata Extraction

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
  - 구조화된 원본 차트 필드를 사용하고 화면에서 종목과 선택한 봉 주기를 읽음
  - OpenCV로 이미지 decode/debug crop 생성
  - RapidOCR ONNX runtime으로 symbol, interval, x축 tick 텍스트 OCR
  - rule parser로 date_range 추정

hybrid
  - 외부 분석이 허용된 요청에서 로컬 OCR 필드가 누락되거나 필수 차트 라벨을 확인할 수 없으면 OpenAI vision 호출
  - OPENAI_API_KEY가 없으면 local_ocr로 안전하게 동작
  - 이미지 외부 전송에 대한 서비스 정책과 사용자 동의가 마련된 경우에만 사용

openai
  - local_ocr 결과를 fallback으로 사용하고 OpenAI vision으로 누락 source metadata 보완
  - OPENAI_API_KEY 필수
```

OpenAI vision prompt는 가상화폐뿐 아니라 주식, ETF, 지수, 원자재, 외환 원본 차트를 지원하며, 원본 종목명과 자산군을 가상화폐 symbol로 변환하지 않는다.

첨부 이미지에는 캔들 구조, 식별 가능한 원본 종목, 현재 선택된 지원 봉 주기가 보여야 한다. 요청값과 파일명은 메타데이터 값을 보완할 수 있지만 화면에 해당 정보가 있다는 근거로 쓰지 않는다. 선택이 모호하거나 라벨이 없으면 의도 분석 및 시세 조회 전에 `needs_clarification`, `missing_fields=["image"]`, `image_replacement_required`를 반환한다. 픽셀 기반 형상 추출에는 날짜 범위가 없어도 된다.

원화 마켓 화면에서는 한글 인식기로 일·주 등을 읽을 수 있다. Docker 빌드 시 모델을 준비하며, 로컬 환경에서는 OCR 의존성 설치 후 `python scripts/prepare_korean_ocr.py`를 한 번 실행한다. 차트 범례의 거래소와 주기, 선택 탭 글자의 대비·테두리·밑줄을 판별 근거로 사용한다. 가격 항목이 인도네시아어로 표시되면 `j`를 시간, `H`를 일 단위로 읽는다. 종목 전환 아이콘이 종목명 일부로 읽힐 수 있는 경우 아이콘을 제외한 글자를 다시 인식한다.

로컬 OCR은 프로세스별로 제한된 독립 RapidOCR instance pool을 사용한다. 기본 pool 크기는 1이며 배포 환경에서 `OCR_ENGINE_POOL_SIZE`를 늘리면 변경 가능한 model instance 하나를 공유하지 않고 여러 OCR 호출을 동시에 실행할 수 있다. 요청은 남은 검색 작업 시간 예산 안에서만 pool slot을 기다린다.

서버 구현:

```text
ChartMetadataExtractor
  - LocalChartMetadataExtractor의 fallback extractor
  - request field > filename/prompt hint 순서로 보완

OpenAIChartMetadataExtractor
  - hybrid/openai backend에서 원본 종목명, 자산군, interval, 날짜 범위를 보완

LocalChartMetadataExtractor
  - 모든 metadata backend의 로컬 우선 단계
  - 종목 및 봉 주기는 구조화된 원본 필드, 화면에서 읽은 라벨, 파일명·프롬프트 힌트 순서로 보완
  - x축 tick 위치를 선형 보간해 visible date range 추정
```

첨부 이미지의 필수 시각 근거가 부족하거나 검색에 필요한 metadata가 누락되면 `needs_clarification`을 반환한다. Extractor 내부에서는 `symbol`, `interval`, `date_range`를 추적하지만 공개 응답 필드는 다음 닫힌 집합만 사용한다.

```text
missing_fields:
- symbol
- timeframe
- asset_class
- instrument_type
- product_form
- image
```

공개 응답은 내부 `interval`을 `timeframe`으로 매핑한다. Date range도 없고 query pattern을 복원할 이미지도 없으면 내부 `date_range`를 노출하지 않고 `image`를 사용한다.

로컬 OCR의 종합 confidence는 symbol, interval, 시간 tick, date range를 합친 진단용 요약값으로 유지한다. 필드 채택은 독립적으로 판단한다. 직접 읽은 interval은 일치하는 OCR/visual 후보의 confidence를 사용한다. 날짜 범위 길이와 candle 수로 interval을 추론한 경우 기간 오차·시간 tick confidence로 계산한 적합도 confidence를 로컬 결과에 기록하며, adapter는 존재하지 않는 OCR interval 후보를 찾는 대신 이 명시적 confidence를 평가한다. 추정 date range는 여전히 충분히 신뢰할 수 있는 시간 tick이 최소 두 개 있어야 한다. 종합 점수가 낮으면 `low_metadata_confidence` warning을 추가하지만 자체 근거가 임계값을 넘은 다른 필드까지 폐기하지 않는다. hybrid mode는 이미지 라벨 확인이 필요할 때도 OpenAI backend를 사용할 수 있다.

지원하는 상장 종목과 봉 주기, 날짜 범위가 확인되면 DB OHLCV를 조회한다. 이미지에서 거래소 없이 거래쌍만 읽혀도 [카탈로그에서 상장 종목을 하나로 확정](../market_data/POLICY_ko.md#원본-식별자)할 수 있다. 종목을 확정할 수 없거나 표시된 거래소가 일치하지 않거나 날짜 범위가 없으면 이미지 형상을 사용한다. 종목이 확정되면 기존 [DB 구간 충족률과 꼬리 보강 규칙](../query_preparation/POLICY_ko.md)을 적용한다.

날짜 구간은 예외적으로 추정값을 허용한다. 로컬 보간에는 사용할 수 있는 x축 날짜 tick이 최소 두 개 필요하다. 날짜 parser는 label 전체를 해석한다. 연도가 잘린 `6-09-03 09:00`을 6월 9일로 바꾸거나, 잘못된 전체 날짜에서 유효한 일부만 떼어 해석하지 않는다. 유효한 tick이 두 개 미만이면 로컬 OCR은 날짜 범위를 미확정으로 두며, 두 개 이상이면 `visible_start_time`, `visible_end_time`을 추정하고 `date_range_is_inferred=true`와 `date_range_inference_reason`을 반환할 수 있다. 날짜 범위가 미확정이어도 이미지 형상 경로를 사용할 수 있으며 DB 조회 기간을 임의로 만들지 않는다.

한국 모바일 주식 차트의 `일`/`주` 선택 탭은 각각 `1d`/`1w`로 해석한다. 날짜축의 `YY/MM/DD`, `MM/DD` 형식을 지원하고, 월 순서가 12월에서 1월로 바뀌는 지점에서 연도를 증가시킨다. 고점·저점 주석 날짜가 날짜축으로 섞이지 않도록 동일한 하단 행에 모인 tick만 사용한다.

원본 차트 정보는 `input_pattern.sourceChart`와 `search_context.sourceChart`에 보존한다. `sourceChart`에는 `assetClass`, `instrumentName`, `symbol`, `exchange`, `interval`, `dateRange`, `instrumentType`, `chartType`, `confidence`, `visibleTimeTicks`, `dateRangeIsInferred`가 포함된다. 원본 차트의 symbol과 검색 후보 symbol은 서로 다른 개념이며, 화면에서 외부 종목명이 확인되면 catalog symbol 없이도 기본 `ANY_SYMBOL` 검색을 진행할 수 있다.

차트 이미지에 timezone이 명시되지 않으면 기본 timezone은 `OPENAI_METADATA_TIMEZONE`을 사용한다. 기본값은 `Asia/Seoul`이다. Binance 모바일 앱처럼 날짜축이 `09:00`으로 표시되는 daily candle은 이 기본 timezone을 기준으로 해석한다.


## Image Fallback Shape Extraction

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

shape point를 만들지 못하면 전체 image fallback은 후보 검색 전에 중단하고 `needs_clarification`, `missing_fields=["image"]`, `image_candle_extraction_failed`를 반환한다. 보간 후 target point 수가 모두 채워졌더라도 직접 검출 coverage가 낮으면 낮은 품질로 판정한다. shape `quality_score`가 `0.35` 미만이면 전체 검색과 최근 tail patch에 사용하지 않는다. 이 저품질 경로는 같은 clarification 상태와 `low_image_quality`를 반환한다. 저품질 tail patch는 건너뛰고 사용 가능한 DB 원본은 그대로 유지한다. Optional warning message는 진단 정보일 뿐이며 클라이언트는 status, warning code, missing field를 기준으로 분기하고 문구를 현지화한다.

가격 패널 검출은 candle 추출 전에 가격 panel 경계를 결정한다. 세로형 모바일 화면에서는 반복되는 긴 세로 grid line을 먼저 사용하고 colored foreground를 두 번째 초기 탐지 방식으로 사용하며, 둘 다 실패할 때만 `layout_fallback`으로 초기 후보를 만든다. 그 후보 안에서 정리된 candle 색상 mask의 행별 활성도를 검사해 위쪽 가격 근거와 아래쪽 거래량 근거 사이에 충분히 긴 비활성 간격이 있는지 찾는다. 간격을 찾으면 그 위치에서 경계를 자르고 `price_volume_split`으로 기록하며, 없으면 초기 경계를 유지한다. `chart_region_detected`는 근거 기반 탐지가 성공했을 때만 true이고, `chart_region_fallback_used`는 정제되지 않은 layout 추정을 별도로 기록한다. fallback도 직접 candle 근거가 동일한 품질 임계값을 통과하면 사용할 수 있다. 이 단계에서 거래량 panel을 분리해 거래량 막대가 가짜 저점 candle로 해석되는 것을 방지한다.

이미지 형상 추출은 검출된 가격 panel에서 같은 색의 몸통 직사각형이 반복되는지 먼저 찾는다. 재표본화 전에 몸통 중심으로 규칙적인 candle 간격을 결정하며 몸통 폭만으로 candle 수를 정하지 않는다. red/green 및 red/blue palette를 지원하며 slot별 후보 수를 제한하고 관측한 candle 범위 사이의 연속성을 이용해 떨어진 글자와 overlay를 제외한다. 꼬리는 해당 몸통 중심에 붙은 같은 색의 stem이어야 하며 중간 빈 pixel은 한 개까지만 허용한다. 몸통은 항상 실측 high/low 안에 있어야 한다. 후보 선택은 관측한 가격 변동을 평활화하지 않는다.

이 경로에는 최소 8개 관측 slot과 55% coverage가 필요하다. 연속 누락이 3개 slot 또는 전체의 12% 중 큰 값보다 길면 구조 기반 경로를 사용하지 않는다. 허용된 누락 slot은 보간하지만 직접 검출 및 꼬리 근거에는 관측한 slot만 집계한다. 같은 전처리 cache에서 candle 수와 형상을 함께 결정한다. palette, 간격, coverage가 불충분하면 기존 binned color와 contour/monochrome fallback을 사용한다. binned color 경로도 선택한 몸통에 연결된 stem만 꼬리로 인정한다. monochrome floating control 제외 정책은 유지한다.

이미지 가격은 선형 min-max 정규화로 상대적인 세로 거리를 보존하며 지수 곡선으로 형상을 변형하지 않는다. 실측 꼬리 표시 좌표는 4개 검색 채널과 별도로 보관한다. 매우 가는 candle에서 몸통과 꼬리의 폭이 구별되지 않으면 내부 경계를 확정할 수 없으므로, 큰 꼬리 비율을 임의로 만드는 대신 관측한 끝점을 유지한다. 품질 점수는 coverage와 검출 근거를 합친 휴리스틱이며 OHLC 복원 정확도의 확률이 아니다. OCR 신뢰도와도 별개다. JPEG 압축, 겹친 지표, 구별되지 않는 pixel은 여전히 복원을 제한한다. 상위 서버의 원본 바이트 보존은 추가 손실을 막지만 이미 없는 원본 정보를 복원하지는 못한다.

최초 요청은 `search_options.window_size`를 받지 않는다. image fallback은 항상 다음 차트 근거에서 candle 수를 먼저 결정한 뒤 내부 fixed-window 크기를 선택한다.

1. 차트 우측 상단의 독립된 candle-count 숫자 badge OCR. 작고 정사각형에 가까운 가격축 또는 현재 candle 표시는 제외한다
2. 관측한 몸통 중심의 규칙적인 간격. 없으면 가격 panel의 세로 경계 에너지에서 얻은 x축 반복 주기
3. interval과 date range에서 계산한 calendar 또는 평일 candle 수
4. 색상·monochrome 연결요소 기반 pixel 후보 수

badge 값은 날짜 범위와 모순되지 않을 때 최우선으로 사용한다. badge가 없으면 x축 주기와 시간 범위 추정치를 결합한다. 시간 근거가 없는 가격/거래량 분리형 모바일 차트에서는 충분한 수의 candle run이 차트의 유의미한 폭을 덮고 중심 간격이 일관될 때만 검출 중심 사이 거리의 중앙값을 우선 물리 pitch로 사용한다. 몸통 폭은 candle pitch로 간주하지 않으며 중심 간격을 구할 수 없을 때만 낮은 신뢰도의 fallback 근거로 유지한다. 고주파 spectral 후보와 좌우 경계 쌍 후보는 이 물리 추정치의 신뢰도까지 반영해 점수화하므로 약한 몸통 폭 근거가 더 강한 주기 근거를 덮어쓰지 않는다. 따라서 fixture 전용 숫자를 넣지 않으면서 합쳐진 연결요소 수가 인위적인 상한이 되는 것을 막는다. 물리적 추정이 없거나 가까운 주기 근거가 없을 때만 연결요소 수를 하한으로 둔 bounded periodic fallback을 사용한다. 작은 candle이 서로 붙어 연결요소 수가 현저히 작아진 경우에는 연결요소 추정치를 폐기한다. 최종 candle 수는 지원 fixed-window 크기인 `12, 24, 48, 72, 96, 120, 144` 중 가장 가까운 값으로 매핑한다. 단순 이미지 확대는 정보량을 늘리지 않으므로 기본 경로에서 사용하지 않는다.

모든 candle 수 근거가 없거나 신뢰할 수 없으면 extractor는 48개 window를 probe하거나 기본값으로 사용하지 않는다. shape 전략과 후보 검색 전에 중단하고 위의 이미지 특징 추출 실패 계약을 반환한다.

추가 운영 보강 항목은 증권사별 panel layout 및 candle 색상 threshold 회귀 fixture 확장이다.


[수동 이미지·OCR 검증](code/LOCAL_VERIFICATION_ko.md)

[영문 문서](../../../eng/search-engine/chart_interpretation/POLICY.md)
