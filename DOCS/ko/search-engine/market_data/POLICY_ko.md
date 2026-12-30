# 시장 데이터와 식별 정책

[문서 안내](../INDEX_ko.md) · [전체 처리 흐름](../PIPELINE_ko.md)

## 소유권

시장·후보 데이터는 PostgreSQL 또는 메모리 어댑터로 조회한다. 사용자·결제·대화·첨부·최종 결과 저장은 Spring이 소유한다. 후보 식별자는 원본 차트가 아니라 매칭된 listing에서 가져온다.

## 원본 식별자

`assetClass`, `instrumentType`, `productForm`은 서로 독립된 분류축이다. 대표 조합은 `equity/common_stock/cash`, `crypto/spot_pair/cash`, `crypto/perpetual_future/derivative`다.

요청에서 심볼을 지정하지 않았고 이미지에서 거래소 없이 심볼만 읽혔다면 정규화한 심볼과 정확히 일치하는 행을 모두 조회한다. 거래소와 지원하는 시장 유형이 확인된 가상자산 상장 종목 중 원본의 신뢰할 수 있는 `instrumentType`과 `productForm`에 맞는 종목만 남긴다. 한 건이면 원본으로 확정하고, 없거나 여러 건이면 이미지 경로를 유지한다. 이때 기초자산으로 검색을 확대하거나 거래소를 추정하거나 호가 자산·시장 우선순위로 선택하지 않는다.

거래소가 없는 이미지의 원본을 식별할 때 검색 대상 필터 `market_types`는 사용하지 않는다. 필터의 첫 항목이 다른 시장이어도 입력 패턴과 체크포인트에는 원본으로 확정한 시장을 기록한다. 이미지에 거래소가 명시되면 기존처럼 해당 거래소에 같은 거래쌍이 있어야 한다.

## Listing ID

각 결과의 정식 식별자는 `candidateListing`이다. 검색과 랭킹은 매칭된 후보의 이 객체를 응답까지 그대로 보존하며, `sourceChart`의 식별 정보를 복사하거나 응답 조립 단계에서 Binance 기본값을 만들지 않는다. `chartTarget.listingId`는 반드시 `candidateListing.listingId`와 같아야 한다.

현재 Binance catalog의 listing ID 예시는 다음과 같다.

```text
USD_M_FUTURES  -> binance-perp-btcusdt
SPOT           -> binance-spot-btcusdt
COIN_M_FUTURES -> binance-coinm-perp-btcusd
```

향후 주식, ETF, 원자재 등 다른 corpus는 후보 catalog에서 자체적인 안정적 listing ID를 제공해야 한다.

## 지원 후보 데이터

단기봉 `5m`, `15m`, `30m` 후보 corpus는 Binance `BTCUSDT`, `ETHUSDT`의 `SPOT`, `USD_M_FUTURES` listing으로 제한한다.

## 저장된 분류 계약

후보 SQL은 Spring 소유 V14 catalog의 `asset_class`, `instrument_type`, `product_form` 및 listing 메타데이터 컬럼을 요구한다. 후보 SQL은 후보 limit 전에 저장된 분류 컬럼을 직접 비교한다. 이 조건에서 JSON 변환, 실행 중 `lower/coalesce`, 거래소·market type 기반 추정을 하지 않는다. 빈 필터 목록은 해당 분류축 전체 검색을 의미하며 동일 자산군·상품 유형·상품 형태 및 특정 분류 조건의 의미는 유지한다. ETF는 `equity/etf/cash`일 수 있고 cash는 코인 현물만을 뜻하지 않는다.

catalog 저장 주체는 앞뒤 공백을 제거한 소문자 값을 저장해야 한다. `product_form`은 `cash`, `derivative`, `unknown`이며 자산군·상품 유형의 어휘는 확장 가능하다. 분류가 없으면 근거 있는 원본 정보가 확인되기 전까지 `unknown`으로 저장한다. 검색 중 거래소를 보고 crypto로 추정하지 않는다. PostgreSQL 후보 매퍼도 분류 누락 시 기존 listing 헬퍼가 거래소·market type으로 분류를 채우지 못하도록 한다. 헬퍼의 추정은 명시적인 기존 호환·메모리 호출자용으로 남아 있다.

배포 전 대상 DB 설정으로 `python scripts/audit_candidate_catalog.py`를 실행한다. 종료 코드 0은 세 컬럼 통과, 1은 비정규 데이터, 2는 스키마 누락 또는 DB 접근 실패다. 읽기 전용 연결을 사용하고 집계 건수만 출력하며 데이터를 변경하지 않는다. 지원 스키마 하한은 V14이며 이전 스키마는 Spring 마이그레이션을 적용해야 한다.

데이터 정리와 신규 저장 검증은 catalog 소유자의 책임이다. V14는 당시 Binance 데이터의 분류를 이미 백필했다. 이후 혼합 데이터는 확정된 분류를 보존하고 기존 값을 한 번 소문자·공백 제거 정규화하며 null·빈 문자열은 `unknown`으로 바꾼다. 구체적인 분류는 검토한 원본 메타데이터가 있을 때만 채운다. `stock` -> `equity` 같은 별칭은 별도로 검토한다. 혼합 catalog에 V14의 일괄 crypto 백필을 다시 실행하면 안 된다. 현재 Spring 범용 생성자는 자산군의 `stock` 별칭만 처리하며 세 컬럼을 완전히 정규화하지 않는다. 소유자가 수집·저장 경계의 정규화와 빈 값·비정규 값 차단 및 product-form 어휘 검증, 기존 예외 정리, 관련 통계 갱신을 마이그레이션·유지보수 흐름에 반영해야 한다. 검색서버는 catalog를 수정하거나 `ANALYZE`를 실행하지 않는다.

[영문 문서](../../../eng/search-engine/market_data/POLICY.md)
