# Market Data and Identity Policy

[Documentation map](../INDEX.md) · [End-to-end flow](../PIPELINE.md)

## Ownership

Market and candidate reads use PostgreSQL or memory adapters. User, billing, chat, attachment and final-result writes remain Spring-owned. Candidate identity comes from the matched listing, never from the source chart.

## Source identity

`assetClass`, `instrumentType`, and `productForm` are independent axes. `equity/common_stock/cash`, `crypto/spot_pair/cash`, and `crypto/perpetual_future/derivative` are representative combinations.

When the image supplies a symbol without a venue and the request specifies no symbol, look up all exact matches for the normalized symbol. Only eligible crypto listings with a known exchange and supported market type count. Use reliable source `instrumentType` and `productForm` values to narrow the rows. Resolve the source only if one row remains. Zero or multiple rows keep the image path. This lookup never expands base assets, invents a venue, or chooses by quote or market priority.

Candidate `market_types` filters do not disambiguate an image without a venue. The input pattern and checkpoint preserve the resolved source market even when the first filter names another market. An explicit image venue still requires an exact pair on that venue.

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

## Stored classification contract

Candidate SQL requires the Spring-owned V14 catalog columns `asset_class`, `instrument_type`, and `product_form`, together with the listing metadata columns. Candidate queries compare stored classification columns directly before the candidate limit. There is no JSON conversion, runtime `lower/coalesce`, or exchange/market-type inference in these predicates. Empty filter lists mean unrestricted scope on that axis; resolved same-asset/instrument/product scopes and explicitly selected classes retain their existing meaning. An ETF can be `equity/etf/cash`; cash is not synonymous with crypto spot.

Catalog writers must persist trimmed lowercase values. `product_form` is `cash`, `derivative`, or `unknown`; asset and instrument vocabularies remain extensible. Missing classifications must be recorded as `unknown` unless an authoritative source identifies them. Never infer crypto from a venue at search time. The PostgreSQL candidate mapper also prevents the legacy listing helper from filling missing classification fields from exchange or market type. The helper's inference remains available to explicitly legacy/in-memory callers.

Before rollout, run `python scripts/audit_candidate_catalog.py` with the intended database settings. Exit 0 means all three columns pass; 1 means dirty data; 2 means a missing schema or an inaccessible database. The script uses the normal read-only connection factory, prints aggregate counts only, and makes no data changes. V14 is the supported schema floor; pre-V14 schemas must migrate through Spring rather than use a query fallback.

Data repair and future write validation belong to the catalog owner. Existing V14 backfill already classifies its historical Binance corpus. For later mixed data, preserve established classifications, lowercase/trim existing values once, and turn null/blank values into `unknown`; fill a known classification only from reviewed source metadata. Review legacy aliases such as `stock` -> `equity` separately. Do not rerun V14's blanket crypto backfill on a mixed catalog. The current Spring generic constructor only aliases `stock` for asset class and does not fully canonicalize all three fields: the owner must normalize imports/writes and enforce nonblank canonical values (plus the product-form vocabulary), repair historical exceptions, then refresh affected column statistics through its migration/maintenance flow. Search does not write the catalog or run `ANALYZE`.

[Korean counterpart](../../../ko/search-engine/market_data/POLICY_ko.md)
