# Candle Feature Encoding Policy

[Documentation map](../INDEX.md) · [End-to-end flow](../PIPELINE.md)

## Fixed Window Feature Creation

DB OHLCV source:

```text
OHLCV candles
-> four-channel feature points
-> fixed-window encoding
```

Image extracted source:

```text
Image candle structure points
-> fixed-window encoding
```

MVP embedding v1 uses four values per candle.

```text
price_level
signed_body_ratio
upper_wick_ratio
lower_wick_ratio
```

Supported window sizes:

```text
12
24
48
72
96
120
144
```

[Supported corpus](../market_data/POLICY.md)


## Encoding contract

`chart-window-v1` uses four interleaved channels per candle: normalized log-close, signed body ratio, upper-wick ratio and lower-wick ratio. Dimension is `window_size * 4`. The closest supported size is selected; an equal-distance tie selects the smaller size. Price uses min-max normalization and each channel is resampled to the target length. Volume is excluded from the embedding.

For image sources, the price channel uses linearly normalized vertical position because exact numeric prices may be unavailable. Optional `display_price_level` on internal image points carries measured display geometry only; it is excluded from the embedding and external checkpoint. The four-channel dimension and `chart-window-v1` serialization remain unchanged.

For a positive high-low range in DB OHLCV:

```text
price_level = log(close)
signed_body_ratio = (close - open) / (high - low)
upper_wick_ratio = (high - max(open, close)) / (high - low)
lower_wick_ratio = (min(open, close) - low) / (high - low)
```

Encoding implementation: [encoding.py](../../../../app/candle_features/encoding.py)

## Offline window grid

```text
window size -> stride
12 -> 4
24 -> 8
48 / 72 / 96 / 120 / 144 -> 12
```

[Window/version constants](../../../../app/candle_features/models.py)

[Korean counterpart](../../../ko/search-engine/candle_features/POLICY_ko.md)
