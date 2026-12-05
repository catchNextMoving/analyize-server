"""Group native windows by shape and bound the best compressed score in each disk page."""

import numpy as np

from app.similarity_search.adapters.window_index_features import BINS, WINDOW_TYPE

PAGE_WINDOWS = 128
PAGE_RECORD = np.dtype([*WINDOW_TYPE.descr, ("offset", "<u2")])
_STRUCTURE = ("body", "upper", "lower", "volume")
PAGE_BOUNDS = np.dtype(
    [
        ("page", "<i8"),
        *((name, "<f4", (2, BINS)) for name in ("price", "close")),
        *((name, "u1", (2, BINS)) for name in _STRUCTURE),
        ("direction", "i1", (2, 11)),
        ("std", "<f4", (2,)),
        ("volume_known", "?"),
    ]
)
# An orthonormal cosine basis preserves Euclidean distance. Splitting along
# its axes separates common price trajectories using compact bounding boxes.
_COSINE = np.cos(np.pi * (np.arange(BINS)[:, None] + 0.5) * np.arange(BINS) / BINS)
_COSINE *= np.sqrt(2 / BINS)
_COSINE[:, 0] /= np.sqrt(2)


def _partitions(points, indices):
    if len(indices) <= PAGE_WINDOWS:
        yield indices
        return
    subset = points[indices]
    axis = np.ptp(subset, axis=0).argmax()
    middle = len(indices) // 2
    order = indices[np.argpartition(subset[:, axis], middle)]
    yield from _partitions(points, order[:middle])
    yield from _partitions(points, order[middle:])


def _bounds(values): return np.stack((values.min(axis=0), values.max(axis=0)))  # fmt: skip


def store_pages(db, windows, offsets):
    close = windows["close"].astype(float) / 255
    chart = windows["chart"].reshape(-1, 4, BINS).mean(axis=1) / 255
    price = ((2 * chart + close) / 3) @ _COSINE
    close = close @ _COSINE
    records = np.empty(len(windows), dtype=PAGE_RECORD)
    for name in WINDOW_TYPE.names: records[name] = windows[name]  # fmt: skip # noqa: E701
    records["offset"] = offsets
    leaves = []
    for ix in _partitions(price, np.arange(len(records))):
        page = records[ix]
        item = np.empty(1, dtype=PAGE_BOUNDS)
        item["page"] = db.execute(
            "insert into pages(payload) values(?)", (page.tobytes(),)
        ).lastrowid
        item["price"], item["close"] = _bounds(price[ix]), _bounds(close[ix])
        for name in (*_STRUCTURE, "direction", "std"): item[name] = _bounds(page[name])  # fmt: skip # noqa: E701
        item["volume_known"] = np.isfinite(page["avg_quote"]).all()
        leaves.append(item)
    return np.concatenate(leaves).tobytes()


def _outside(bounds, query): return np.maximum(0, np.maximum(bounds[:,0]-query, query-bounds[:,1]))  # fmt: skip


def _rms(errors): return np.sqrt(np.mean(errors**2, axis=1))  # fmt: skip


class PageQuery:
    def __init__(self, query, detailed):
        self.query = query
        self.detailed = detailed
        self.field = "close" if query.chart is None else "price"
        combined = (
            query.close
            if query.chart is None
            else (
                2 * query.chart.reshape(4, BINS).astype(float).mean(axis=0)
                + query.close
            )
            / 3
        )
        self.point = combined @ _COSINE

    def pages(self, leaves, cutoff):
        if not np.isfinite(cutoff): return leaves["page"]  # fmt: skip # noqa: E701
        query = self.query
        weights = query.weights
        # Triangle inequality bounds 0.60 * OHLC RMS + 0.30 * close RMS
        # by 0.90 * RMS of the combined six-dimensional coordinates.
        geometry = _rms(_outside(leaves[self.field], self.point))
        direction = np.minimum(
            1, _outside(leaves["direction"].astype(float) / 127, query.direction)
        ).mean(axis=1)
        minimum = weights.price_shape * (0.90 * geometry + 0.10 * direction)
        if not self.detailed or query.same_length:
            # A quantized bin mean and a mean of separately quantized bars
            # differ by at most one quantization step for aligned windows.
            slack = 1 / 255 + 2e-6 if self.detailed else 0
            for name, expected, weight in (
                ("body", query.body, weights.candle_shape),
                ("upper", query.upper, weights.wick / 2),
                ("lower", query.lower, weights.wick / 2),
                ("volume", query.volume, weights.volume_pattern),
            ):
                if expected is None or not weight: continue  # fmt: skip # noqa: E701
                error = _rms(_outside(leaves[name].astype(float) / 255, expected))
                if name == "volume": error *= leaves["volume_known"]  # fmt: skip # noqa: E701
                minimum += weight * np.maximum(0, error - slack)
        if query.std is not None and weights.volatility:
            closest = np.clip(
                query.std,
                leaves["std"][:, 0].astype(float),
                leaves["std"][:, 1].astype(float),
            )
            minimum += (
                weights.volatility
                * np.abs(closest - query.std)
                / np.maximum(np.maximum(closest, query.std), 1e-12)
            )
        return leaves["page"][minimum <= (cutoff + 2e-6) * query.total_weight]
