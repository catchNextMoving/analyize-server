"""Compare raw log-price windows to the directly observed slots of a chart."""

from math import log

import numpy as np

from app.candle_features.observed_slots import observed_bins


class ObservedPricePattern:
    def __init__(self, columns, mask):
        self.length = len(mask)
        self.slots = np.flatnonzero(mask)
        self.bins = observed_bins(mask)
        # Axes are OHLC channel, candidate window, and observed slot.
        self.prices = np.asarray(columns, dtype=float)[:, None, :]
        self.envelope, self.body, self.wicks = self._summaries(self.prices)

    def _summaries(self, prices):
        opening, high, low, closing = prices
        span = high - low

        def ratio(delta): return np.divide(delta, span, out=np.zeros_like(delta), where=span > 0)  # fmt: skip

        ratios = np.stack(
            (
                ratio(closing - opening),
                ratio(high - np.maximum(opening, closing)),
                ratio(np.minimum(opening, closing) - low),
            )
        )
        envelope = np.stack(
            [np.stack((high[:, b].max(1), low[:, b].min(1))) for b in self.bins], axis=2
        )
        means = np.stack([ratios[:, :, b].mean(axis=2) for b in self.bins], axis=2)
        return envelope, means[0], means[1:]

    def similarities(self, log_prices):
        last = log_prices.shape[-1] - 1
        position = self.slots * (last / (self.length - 1))
        left = np.minimum(position.astype(int), last)
        fraction = position - left
        samples = (
            log_prices[:, :, left] * (1 - fraction)
            + log_prices[:, :, np.minimum(last, left + 1)] * fraction
        )
        floor = samples[2].min(axis=1, keepdims=True)
        span = samples[1].max(axis=1, keepdims=True) - floor
        norm = np.divide(
            samples - floor, span, out=np.full_like(samples, 0.5), where=span > 0
        )
        envelope, body, wicks = self._summaries(norm)
        trace_error = np.sqrt(np.mean((norm - self.prices) ** 2, axis=(0, 2)))
        envelope_error = np.sqrt(np.mean((envelope - self.envelope) ** 2, axis=(0, 2)))
        return (
            1 - 0.625 * trace_error - 0.375 * envelope_error,
            1 - np.mean(abs(body - self.body), axis=1) / 2,
            1 - np.mean(abs(wicks - self.wicks), axis=(0, 2)),
        )

    def score_candles(self, candles):
        values = np.asarray(
            [
                [log(getattr(c, field)) for c in candles]
                for field in ("open", "high", "low", "close")
            ]
        )
        price, body, wick = self.similarities(values[:, None, :])
        return dict(
            price_shape=float(price[0]),
            candle_shape=float(body[0]),
            wick=float(wick[0]),
            volume_pattern=0.0,
            volatility=0.0,
        )
