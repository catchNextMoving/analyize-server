# 시장 데이터와 식별 정책

[문서 안내](../INDEX_ko.md) · [전체 처리 흐름](../PIPELINE_ko.md)

## 소유권

시장·후보 데이터는 PostgreSQL 또는 메모리 어댑터로 조회한다. 사용자·결제·대화·첨부·최종 결과 저장은 Spring이 소유한다. 후보 식별자는 원본 차트가 아니라 매칭된 listing에서 가져온다.

## 원본 식별자

`assetClass`, `instrumentType`, `productForm`은 서로 독립된 분류축이다. 대표 조합은 `equity/common_stock/cash`, `crypto/spot_pair/cash`, `crypto/perpetual_future/derivative`다.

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

[영문 문서](../../../eng/search-engine/market_data/POLICY.md)
