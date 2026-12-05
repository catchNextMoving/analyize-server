# 검색 의도 정책

[문서 안내](../INDEX_ko.md) · [전체 처리 흐름](../PIPELINE_ko.md)

## Natural Language Search Intent Resolution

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

[의도 해석 구현과 제공자 경계](code/ADAPTERS_ko.md)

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

현물과 선물을 함께 나열하면 두 시장의 후보를 함께 채점한다. 요청에 `market_types`를 직접 지정하면 그 범위를 우선한다. 서로 충돌하는 시장 제한이나 자연어로 특정 시장을 제외하는 조건에는 미지원 조건 경고를 반환한다.

후보에서 제외하라는 문구에만 등장한 종목은 입력 차트의 원본 종목으로 해석하지 않는다. `BTCUSDT와 ETHUSDT 제외`처럼 거래쌍을 나열하면 마지막의 제외 조건을 각 종목에 적용한다. 별도의 원본 종목 언급, 파일명, OCR 결과나 구조화된 입력이 같은 종목을 가리키면 원본으로 사용할 수 있다. `WUSDT`, `1INCHUSDT`, `LUNA2USDT`처럼 기준 자산명이 한 글자이거나 숫자를 포함한 USDT 거래쌍도 원본 종목과 후보 제외 조건에 사용할 수 있다. 숫자와 USDT 단위만 적힌 금액은 종목 힌트로 사용하지 않는다.

통합 응답과 `/input-pattern`에서 입력 경고를 반환한다. Spring은 이를 checkpoint와 함께 저장해 최종 결과와 재조회까지 유지한다. `/results`는 원문을 받지 않아 입력 경고를 재생성하지 않는다. 응답 DTO, `search_context`, effective options hash 계산식은 유지하며 계정 등급은 검색 옵션에 포함하지 않는다.

[영문 문서](../../../eng/search-engine/search_intent/POLICY.md)
