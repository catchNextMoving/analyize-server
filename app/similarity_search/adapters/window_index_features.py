"""Compact summaries for proposing native windows; final scores always use live candles."""

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from app.candle_features.encoding import resample_series
from app.similarity_search.adapters.sliding_distances import aligned_rms_by_start
from app.similarity_search.turnover import cumulative_turnover, turnover_penalty

INDEX_VERSION = 3
DETAIL_TYPE = np.dtype(
    [("body", "u1"), ("upper", "u1"), ("lower", "u1"), ("volume", "<f8")]
)
BINS = 6
MAX_CHUNK_WINDOWS = 8192
PRICE_FIELDS = ("open", "high", "low", "close")
BAR_TYPE = np.dtype(
    [
        ("start", ">i8"),
        ("end", ">i8"),
        *((key, ">f8") for key in (*PRICE_FIELDS, "quote")),
    ]
)
WINDOW_TYPE = np.dtype(
    [
        ("start", "<i8"),
        ("end", "<i8"),
        ("chart", "u1", (4 * BINS,)),
        *(
            (key, "u1", (BINS,))
            for key in ("close", "body", "upper", "lower", "volume")
        ),
        ("direction", "i1", (11,)),
        ("std", "<f4"),
        ("avg_quote", "<f8"),
        ("max_quote", "<f8"),
    ]
)


def _normalize(values):
    low = values.min(axis=1, keepdims=True)
    span = values.max(axis=1, keepdims=True) - low
    return np.divide(values - low, span, out=np.full(values.shape, 0.5), where=span > 0)


def _bin(values): return values.reshape(len(values), BINS, -1).mean(axis=2)  # fmt: skip


def _pack(values): return np.rint(255*np.clip(_bin(values),0,1)).astype(np.uint8)  # fmt: skip


def _structure(opening, high, low, closing):
    width = high - low

    def ratio(x): return np.divide(x,width,out=np.zeros_like(x),where=width>0)  # fmt: skip

    return (
        (ratio(closing - opening) + 1) / 2,
        ratio(high - np.maximum(opening, closing)),
        ratio(np.minimum(opening, closing) - low),
    )


def encode_details(bars, starts):
    detail = np.empty(len(bars), dtype=DETAIL_TYPE)
    columns = _structure(*(bars[key].astype(float) for key in PRICE_FIELDS))
    for key, col in zip(("body","upper","lower"),columns,strict=True): detail[key] = np.rint(255*np.clip(col,0,1))  # fmt: skip # noqa: E701
    detail["volume"] = np.log1p(bars["quote"].astype(float))
    offsets = np.searchsorted(bars["start"], starts).astype("<u2")
    return detail.tobytes(), offsets.tobytes()


def encode_windows(bars, size, step_micros):
    if len(bars) < size: return np.empty(0,dtype=WINDOW_TYPE)  # fmt: skip # noqa: E701
    stamp = bars["start"]
    gaps = np.r_[0, np.cumsum(np.diff(stamp) != step_micros)]
    starts = np.flatnonzero(gaps[size - 1 :] == gaps[: len(stamp) - size + 1])
    result = np.empty(len(starts), dtype=WINDOW_TYPE)
    result["start"], result["end"] = stamp[starts], bars["end"][starts + size - 1]
    opening, high, low, closing = prices = tuple(
        bars[key].astype(float) for key in PRICE_FIELDS
    )
    quotes = bars["quote"].astype(float)
    invalid_price = (
        (low <= 0)
        | (high < np.maximum(opening, closing))
        | (low > np.minimum(opening, closing))
    )
    if (
        invalid_price.any()
        or not all(np.isfinite(x).all() for x in prices)
        or np.any(np.isinf(quotes) | (quotes < 0))
    ):
        raise ValueError("invalid candle values for window index")
    price = [sliding_window_view(np.log(x), size) for x in prices]
    candle = [sliding_window_view(x, size) for x in _structure(*prices)]
    volume = sliding_window_view(quotes, size)
    positions = np.arange(12) * ((size - 1) / 11)
    left = positions.astype(int)
    right = np.minimum(left + 1, size - 1)
    frac = positions - left
    for first in range(0, len(starts), 512):
        ix = starts[first : first + 512]
        out = result[first : first + len(ix)]
        low = price[2][ix].min(axis=1, keepdims=True)
        span = price[1][ix].max(axis=1, keepdims=True) - low
        for i, series in enumerate(price):
            means = _bin(series[ix])
            norm = np.divide(
                means - low, span, out=np.full(means.shape, 0.5), where=span > 0
            )
            out["chart"][:, i * BINS : (i + 1) * BINS] = np.rint(
                255 * np.clip(norm, 0, 1)
            )
        close = price[3][ix]
        normalized = _normalize(close)
        out["close"] = _pack(normalized)
        out["std"] = (close - close[:, :1]).std(axis=1)
        aligned = normalized[:, left] * (1 - frac) + normalized[:, right] * frac
        out["direction"] = np.rint(127 * np.diff(aligned, axis=1))
        for name,series in zip(("body","upper","lower"),candle,strict=True): out[name]=_pack(series[ix])  # fmt: skip # noqa: E701
        raw = volume[ix]
        known = np.isfinite(raw).all(axis=1)
        out["volume"] = _pack(_normalize(np.log1p(np.where(known[:, None], raw, 0.0))))
        out["avg_quote"] = raw.mean(axis=1)
        out["max_quote"] = raw.max(axis=1)
    return result


def _close_scale(close, shared):
    centered = close - close.mean(axis=1, keepdims=True)
    variance = np.sum(centered**2, axis=1)
    covariance = np.sum(
        centered * (shared - shared.mean(axis=1, keepdims=True)), axis=1
    )
    return np.clip(
        np.divide(
            covariance, variance, out=np.ones_like(variance), where=variance > 1e-6
        ),
        0,
        1,
    )


class WindowIndexQuery:
    def __init__(self, feature, pattern, size):
        self.weights = pattern.weights
        self.total_weight = sum(
            getattr(self.weights, name)
            for name in (
                "price_shape",
                "candle_shape",
                "wick",
                "volume_pattern",
                "volatility",
            )
        )
        self.size = size

        def bins(values): return _bin(np.asarray(resample_series(list(values),size),dtype=np.float32)[None,:])[0]  # fmt: skip

        close, body, upper, lower = [feature.vector[i::4] for i in range(4)]
        length = max(len(close), size)
        self.structure = [
            np.asarray(resample_series(list(v), length)) for v in (body, upper, lower)
        ]
        self.structure[0] = (self.structure[0] + 1) / 2
        self.turnover_cdf = pattern.turnover_cdf
        self.full_volume = (
            None
            if pattern.quote_pattern is None
            else np.asarray(
                resample_series(
                    list(pattern.quote_pattern), max(len(pattern.quote_pattern), size)
                )
            )
        )
        self.same_length = len(close) == size and (
            pattern.quote_pattern is None or len(pattern.quote_pattern) == size
        )
        self.close = bins(close)
        self.body = (bins(body) + 1) / 2
        self.upper = bins(upper)
        self.lower = bins(lower)
        self.direction = np.diff(resample_series(list(close), 12)).astype(np.float32)
        self.chart = (
            np.concatenate([bins(col) for col in pattern.columns])
            if len(pattern.columns) == 4
            else None
        )
        self.volume = (
            bins(pattern.quote_pattern) if pattern.quote_pattern is not None else None
        )
        self.std = pattern.log_price_std
        self.close_scale = (
            _close_scale(self.close[None, :], self.chart[None, -BINS:])[0]
            if self.chart is not None
            else None
        )

    def turn_errors(self, rows, coarse):
        # Each pair of adjacent samples describes movement inside one of six
        # bins. Equal bin means can hide opposite moves. Approximate the
        # missing within-bin variance on both the close and shared OHLC axes.
        close = rows["close"].astype(float) / 255
        chart = rows["chart"].astype(float) / 255
        native_turns = rows["direction"][:, ::2].astype(float) / 127
        query_turns = self.direction[::2]
        native_scale = _close_scale(close, chart[:, -BINS:])
        fine = np.mean((native_turns - query_turns) ** 2, axis=1) / 4
        geometry_fine = (
            np.mean(
                (native_turns * native_scale[:, None] - query_turns * self.close_scale)
                ** 2,
                axis=1,
            )
            / 4
        )
        close_mse = np.mean((close - self.close) ** 2, axis=1)
        chart_mse = np.mean((chart - self.chart) ** 2, axis=1)
        return (
            coarse
            + 0.30 * (np.sqrt(close_mse + fine) - np.sqrt(close_mse))
            + 0.60 * (np.sqrt(chart_mse + geometry_fine) - np.sqrt(chart_mse))
        )

    def structure_error(self, bars, offsets):
        error = np.zeros(len(offsets))
        weights = self.weights
        for name, expected, weight in zip(
            ("body", "upper", "lower"),
            self.structure,
            (weights.candle_shape, weights.wick / 2, weights.wick / 2),
            strict=True,
        ):
            if weight:
                distances = aligned_rms_by_start(
                    bars[name].astype(float) / 255, expected, self.size
                )
                error += weight * distances[offsets]
        return error

    def volume_error(self, bars, offsets):
        windows = sliding_window_view(bars["volume"], self.size)
        expected = self.full_volume
        positions = np.arange(len(expected)) * ((self.size - 1) / (len(expected) - 1))
        left = positions.astype(int)
        right = np.minimum(left + 1, self.size - 1)
        fraction = positions - left
        error = np.empty(len(offsets))
        for start in range(0, len(offsets), 512):
            chunk = slice(start, start + 512)
            log_volume = windows[offsets[chunk]]
            values = _normalize(log_volume)
            if len(expected)!=self.size: values = values[:,left]*(1-fraction)+values[:,right]*fraction  # fmt: skip # noqa: E701
            rms = np.sqrt(np.mean((values - expected) ** 2, axis=1))
            if self.turnover_cdf is not None:
                rms += turnover_penalty(
                    self.turnover_cdf, cumulative_turnover(np.expm1(log_volume))
                )
            error[chunk] = np.minimum(1.0, rms)
        return error

    def errors(self, data, cutoff, detail=None):
        weights = self.weights
        if self.chart is None:
            delta = data["close"].astype(np.float32) / 255 - self.close
            primary = np.sqrt(np.mean(delta**2, axis=1))
            primary_weight = 0.90
        else:
            delta = data["chart"].astype(np.float32) / 255 - self.chart
            primary = np.sqrt(np.einsum("ij,ij->i", delta, delta) / (4 * BINS))
            primary_weight = 0.60
        # Other error terms are nonnegative and availability can only reduce
        # the denominator. This bound prunes the compressed ranking only.
        total_weight = self.total_weight
        lower = primary_weight * weights.price_shape * primary
        structure = None
        if detail is not None:
            bars, offsets = detail
            structure = self.structure_error(bars, offsets)
            lower = lower + structure
            if weights.volatility and self.std is not None:
                std = data["std"].astype(float)
                lower += (
                    weights.volatility
                    * np.abs(std - self.std)
                    / np.maximum(np.maximum(std, self.std), 1e-12)
                )
            if self.same_length and weights.volume_pattern and self.volume is not None:
                # Bin means bound the full RMS, allowing half a byte step for rounding.
                delta = data["volume"].astype(np.float32) / 255 - self.volume
                volume = np.sqrt(np.mean(delta**2, axis=1))
                lower += (
                    weights.volume_pattern
                    * np.isfinite(data["avg_quote"])
                    * np.maximum(0, volume - 0.5 / 255 - 2e-6)
                )
        ix = np.flatnonzero(lower <= (cutoff + 1e-7) * total_weight)
        if not len(ix): return ix, np.empty(0, dtype=float)  # fmt: skip # noqa: E701
        rows = data[ix]

        def rms(key, query): return np.sqrt(np.mean((rows[key].astype(np.float32)/255-query)**2,axis=1))  # fmt: skip

        close_error = primary[ix] if self.chart is None else rms("close", self.close)
        direction_error = np.minimum(
            1, np.abs(rows["direction"].astype(np.float32) / 127 - self.direction)
        ).mean(axis=1)
        price_error = 0.30 * close_error + 0.60 * primary[ix] + 0.10 * direction_error
        if detail is None:
            structure = (
                weights.candle_shape * rms("body", self.body)
                + weights.wick
                * (rms("upper", self.upper) + rms("lower", self.lower))
                / 2
            )
        else:
            structure = structure[ix]
        error = weights.price_shape * price_error + structure
        weight = np.full(
            len(rows),
            weights.price_shape + weights.candle_shape + weights.wick,
            dtype=float,
        )
        if self.volume is not None and weights.volume_pattern:
            known = np.isfinite(rows["avg_quote"])
            weight += known * weights.volume_pattern
            if detail is None:
                error += known * weights.volume_pattern * rms("volume", self.volume)
            else:
                possible = known & (error <= (cutoff + 1e-7) * total_weight)
                error[possible] += weights.volume_pattern * self.volume_error(
                    bars, offsets[ix[possible]]
                )
                error[known & ~possible] = np.inf
        if self.std is not None and weights.volatility:
            std = rows["std"].astype(float)
            error += (
                weights.volatility
                * np.abs(std - self.std)
                / np.maximum(np.maximum(std, self.std), 1e-12)
            )
            weight += weights.volatility
        return ix, np.divide(error, weight, out=np.ones_like(error), where=weight > 0)
