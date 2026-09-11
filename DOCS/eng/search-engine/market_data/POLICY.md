# Market Data and Identity Policy

[Documentation map](../INDEX.md) · [End-to-end flow](../PIPELINE.md)

## Ownership

Market and candidate reads use PostgreSQL or memory adapters. User, billing, chat, attachment and final-result writes remain Spring-owned. Candidate identity comes from the matched listing, never from the source chart.

## Source identity

`assetClass`, `instrumentType`, and `productForm` are independent axes. `equity/common_stock/cash`, `crypto/spot_pair/cash`, and `crypto/perpetual_future/derivative` are representative combinations.

## Listing ID

Each result is identified by `candidateListing`. Search and ranking preserve this object from the matched candidate; they never copy identity fields from `sourceChart` and never invent a Binance default in response assembly. `chartTarget.listingId` must equal `candidateListing.listingId`.

The current Binance catalog uses these listing IDs:

```text
USD_M_FUTURES  -> binance-perp-btcusdt
SPOT           -> binance-spot-btcusdt
COIN_M_FUTURES -> binance-coinm-perp-btcusd
```

Future equity, ETF, commodity, and other corpora must provide their own stable listing IDs through the candidate catalog.

## Supported corpus

The short-interval `5m`, `15m`, and `30m` candidate corpus is limited to Binance `BTCUSDT` and `ETHUSDT` listings for both `SPOT` and `USD_M_FUTURES`.

[Korean counterpart](../../../ko/search-engine/market_data/POLICY_ko.md)
