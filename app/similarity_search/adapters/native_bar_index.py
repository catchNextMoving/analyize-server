"""Nominate native mixed-channel windows from a published snapshot; verify them live."""

import logging
import sqlite3
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import BoundedSemaphore, Event, Lock
from time import monotonic, sleep
from uuid import UUID

import numpy as np

from app.candle_features.encoding import resample_series
from app.candle_features.models import SUPPORTED_WINDOW_SIZES
from app.core.deadline import SearchDeadlineExceeded, remaining_timeout_seconds
from app.market_data.intervals import interval_duration
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.mixed_history_bounds import AlignedMoments
from app.similarity_search.adapters.postgres_bounded_windows import _supports_interval
from app.similarity_search.adapters.postgres_channel_windows import _has_volume_filters
from app.similarity_search.adapters.postgres_history_blocks import PRICE_FIELDS
from app.similarity_search.adapters.postgres_projected_windows import (
    _eligible_volume_windows,
    _source_overlap_bounds,
)
from app.similarity_search.adapters.price_history_bounds import _rolling_extreme
from app.similarity_search.models import SearchOptions

logger = logging.getLogger(__name__)
BAR_INDEX = "native-bars.sqlite3"
VERSION = 1
BLOCK_SIZE = 16384
FIELDS = (*PRICE_FIELDS, "quote_asset_volume")
BARS = np.dtype(
    [("start", ">i8"), ("end", ">i8"), *((field, ">f8") for field in FIELDS)]
)
PG_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
US = timedelta(microseconds=1)
WORKERS = 4
_POOL = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="native-bar-read")
# Bound concurrent sweeps and let each resubmit small batches at the back of
# the shared worker queue so the first request does not monopolize the scan.
_ADMISSION = BoundedSemaphore(WORKERS)
_MEASURED_IMAGE_SWEEP = BoundedSemaphore(1)
_BATCH_BARS = 262144
_OPEN_LOCK = Lock()
_PER_CHUNK = 64
_PER_SHARD = 8192
_LEADER = np.dtype(
    [("error", "f8"), ("id", "i8"), ("interval", "i4"), ("size", "i4"), ("start", "i8")]
)
_ERRORS = (sqlite3.Error, OSError, ValueError, OverflowError)


def _reader(path):
    uri = path.resolve().as_uri() + "?mode=ro"
    # A deferred BEGIN does not pin a WAL snapshot. On Windows concurrent
    # first readers can collide while SQLite opens its shared-memory file.
    with _OPEN_LOCK:
        for attempt in range(4):
            db = sqlite3.connect(uri, uri=True, timeout=0.35)
            try:
                db.execute("pragma mmap_size=2147418112")
                db.setlimit(
                    sqlite3.SQLITE_LIMIT_LENGTH, (BLOCK_SIZE + 16) * BARS.itemsize
                )
                db.execute("begin")
                db.execute("select rootpage from sqlite_schema limit 1").fetchone()
                return db
            except sqlite3.Error as exc:
                db.close()
                code = getattr(exc, "sqlite_errorcode", 0) & 255
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or attempt == 3: raise  # fmt: skip # noqa: E701
                sleep(0.025 * (attempt + 1))


def _aligned(values,n): return np.asarray(resample_series(list(values),n),dtype=np.float32)  # fmt: skip


class _Distance:
    def __init__(self, values, n):
        self.query = _aligned(values, n)
        self.mean = self.query.mean()
        self.square = np.mean(self.query**2)

    def normalized(self, values, mean, square, low, span):
        dot = np.correlate(values, self.query) / len(self.query)
        error = (
            square
            + low * (low - 2 * mean)
            - 2 * span * (dot - low * self.mean)
            + span**2 * self.square
        )
        constant = 0.25 - self.mean + self.square
        return np.sqrt(
            np.maximum(
                0,
                np.divide(
                    error, span**2, out=np.full_like(error, constant), where=span > 0
                ),
            )
        )


class _Channels:
    def __init__(self, bars):
        opening, high, low, closing = (bars[k].astype(float) for k in PRICE_FIELDS)
        width = high - low
        self.structure = [
            np.divide(x, width, out=np.zeros_like(width), where=width > 0).astype("f4")
            for x in (
                closing - opening,
                high - np.maximum(opening, closing),
                np.minimum(opening, closing) - low,
            )
        ]
        prices = np.log([opening, high, low, closing])
        prices -= prices[3, 0]
        self.middle = prices.mean(axis=0).astype("f4")
        self.high, self.low = prices[1:3].astype("f4")
        self.close = prices[3]
        volume = np.log1p(bars["quote_asset_volume"])
        self.known = np.isfinite(volume)
        origin = volume[self.known][0] if self.known.any() else 0
        self.volume = np.where(self.known, volume - origin, 0).astype("f4")

        def prefix(x): return np.r_[0.,np.cumsum(x,dtype=float)]  # fmt: skip

        self.sums = [
            (prefix(x), prefix(x * x)) for x in (self.middle, self.close, self.volume)
        ]
        self.squares = [prefix(x * x) for x in self.structure]
        self.by_size = {}
        self.aligned_deviations = {}

    def aligned_deviation(self, alignment):
        key = alignment.size, alignment.length
        if key not in self.aligned_deviations:
            mean, second = alignment.moments(self.close)
            self.aligned_deviations[key] = np.sqrt(np.maximum(0, second - mean * mean))
        return self.aligned_deviations[key]

    def moments(self, n):
        if n not in self.by_size:

            def mean(prefix): return ((prefix[n:]-prefix[:-n])/n).astype("f4")  # fmt: skip

            low = _rolling_extreme(self.low, n, np.minimum)
            volume_low = _rolling_extreme(self.volume, n, np.minimum)
            cm, cs = ((x[n:] - x[:-n]) / n for x in self.sums[1])
            self.by_size[n] = (
                low,
                _rolling_extreme(self.high, n, np.maximum) - low,
                tuple(mean(x) for x in self.sums[0]),
                tuple(mean(x) for x in self.squares),
                np.sqrt(np.maximum(0, cs - cm**2)),
                True
                if self.known.all()
                else _rolling_extreme(self.known, n, np.minimum),
                volume_low,
                _rolling_extreme(self.volume, n, np.maximum) - volume_low,
                tuple(mean(x) for x in self.sums[2]),
            )
        return self.by_size[n]


class _Query:
    def __init__(self, size, feature, pattern):
        self.size = size
        self.weights = pattern.weights
        self.price = _Distance(np.mean(pattern.columns, axis=0), size)
        self.structure = [_Distance(feature.vector[i::4], size) for i in (1, 2, 3)]
        self.volume = (
            _Distance(pattern.quote_pattern, size)
            if pattern.quote_pattern is not None
            else None
        )
        self.std = None
        self.volatility_alignment = None
        if pattern.log_close_pattern is not None and self.weights.volatility:
            values = (
                np.asarray(pattern.log_close_pattern) - pattern.log_close_pattern[0]
            )
            length = max(size, len(values))
            self.std = np.std(resample_series(list(values), length))
            if length > size: self.volatility_alignment = AlignedMoments(size,length)  # fmt: skip # noqa: E701

    def errors(self, cols):
        n = self.size
        w = self.weights

        lo, span, price_moments, squares, std, known, low, height, volume_moments = (
            cols.moments(n)
        )
        error = w.price_shape * self.price.normalized(
            cols.middle, *price_moments, lo, span
        )
        weight = np.full(len(lo), w.price_shape + w.candle_shape + w.wick, dtype="f4")
        for metric, series, square, value in zip(
            self.structure,
            cols.structure,
            squares,
            (w.candle_shape / 2, w.wick / 2, w.wick / 2),
            strict=True,
        ):
            if value:
                cross = np.correlate(series, metric.query) / n
                error += value * np.sqrt(
                    np.maximum(0, square + metric.square - 2 * cross)
                )
        if self.std is not None and w.volatility:
            if self.volatility_alignment: std = cols.aligned_deviation(self.volatility_alignment)  # fmt: skip # noqa: E701
            error += (
                w.volatility
                * np.abs(std - self.std)
                / np.maximum(1e-12, np.maximum(std, self.std))
            )
            weight += w.volatility
        if self.volume is not None and w.volume_pattern:
            volume = self.volume.normalized(cols.volume, *volume_moments, low, height)
            error += w.volume_pattern * known * volume
            weight += w.volume_pattern * known
        return np.divide(error, weight, out=np.ones_like(error), where=weight > 0)


def _trim(rows, limit):
    if len(rows)<=limit: return rows  # fmt: skip # noqa: E701
    # A deterministic boundary matters for flat shapes and duplicated listings.
    kth = np.partition(rows["error"], limit - 1)[limit - 1]
    tied = rows[rows["error"] == kth]
    better = rows[rows["error"] < kth]
    needed = limit - len(better)
    if len(tied)>needed: tied=np.sort(tied,order=["id","interval","size","start"])[:needed]  # fmt: skip # noqa: E701
    return np.concatenate((better, tied))


@dataclass
class _Batch:
    jobs: list[tuple[dict, CandleInterval]]
    queries: dict[CandleInterval, list[_Query]]
    options: SearchOptions
    frames: list[CandleInterval]
    deadline: Callable[[], bool]
    cancel: Event
    future: Future = field(default_factory=Future)
    leaders: np.ndarray = field(default_factory=lambda: np.empty(0, dtype=_LEADER))
    pending: list = field(default_factory=list)

    def stopped(self): return self.cancel.is_set() or self.deadline()  # fmt: skip

    def collect(self, row, frame, size, errors, starts):
        entries = np.empty(len(starts), dtype=_LEADER)
        entries["error"], entries["start"], entries["id"] = (
            errors,
            starts,
            row["market_symbol_id"],
        )
        entries["size"], entries["interval"] = size, self.frames.index(frame)
        self.pending.append(entries)
        if len(self.pending)>=128: self.flush()  # fmt: skip # noqa: E701

    def flush(self):
        if self.pending:
            self.leaders = _trim(
                np.concatenate([self.leaders, *self.pending]), _PER_SHARD
            )
            self.pending.clear()
        return self.leaders


def _limits(options):
    lo = (
        (options.start_time_from - PG_EPOCH) // US
        if options.start_time_from
        else -(2**63)
    )
    hi = (options.end_time_to - PG_EPOCH) // US if options.end_time_to else 2**63 - 1
    return lo, hi


def _scan_series(db, series, frame, active):
    # Only reads from the same published generation, catalog job and date bounds
    # can share a block. Query-specific exclusions and volume filters stay separate.
    lo, hi = _limits(active[0].options)
    market = active[0].jobs[series][0]["market_symbol_id"]
    step = interval_duration(frame) // US
    plans = []
    history = max(SUPPORTED_WINDOW_SIZES) - 1
    shift = (PG_EPOCH - datetime(1970, 1, 1, tzinfo=UTC)) // US
    for batch in active:
        row, _ = batch.jobs[series]
        excluded = _source_overlap_bounds(
            dict(row, interval_code=frame.value), batch.options.query_window_exclusion
        )
        queries = batch.queries[frame]
        plans.append((batch, row, excluded, queries))
    tail = np.empty(0, dtype=BARS)
    for count, raw in db.execute(
        "select count,blob from chunks where frame=? and id=? and hi>=? and lo<=? order by lo",
        (frame.value, market, lo, hi),
    ):
        if all(batch.stopped() for batch in active): return  # fmt: skip # noqa: E701
        if not 0 < count <= BLOCK_SIZE or len(raw) != count * BARS.itemsize:
            raise ValueError("invalid native bar chunk")
        data = np.concatenate((tail, np.frombuffer(raw, dtype=BARS)), dtype=BARS)
        previous = len(tail)
        # Keep the centering origin independent of the other active queries.
        tail = data[-history:].copy()
        times, ends = data["start"], data["end"]
        gaps = np.cumsum(np.r_[False, np.diff(times) != step])
        cols = _Channels(data)
        regular = {}
        for batch, row, excluded, queries in plans:
            if batch.stopped(): continue  # fmt: skip # noqa: E701
            for query in queries:
                n = query.size
                count = len(data) - n + 1
                if count<=0: continue  # fmt: skip # noqa: E701
                if n not in regular:
                    valid = (
                        (gaps[n - 1 :] == gaps[:count])
                        & (times[:count] >= lo)
                        & (ends[n - 1 :] <= hi)
                    )
                    valid[: max(0, previous - n + 1)] = False
                    regular[n] = valid
                valid = regular[n]
                if excluded: valid = valid & ((times[:count]>=excluded[1]-shift)|(ends[n-1:]<=excluded[0]-shift))  # fmt: skip # noqa: E701
                if _has_volume_filters(batch.options):
                    valid = valid & _eligible_volume_windows(
                        data["quote_asset_volume"], n, batch.options
                    )
                if not valid.any(): continue  # fmt: skip # noqa: E701
                errors = query.errors(cols)
                errors[~valid | ~np.isfinite(errors)] = np.inf
                k = min(_PER_CHUNK, count)
                cutoff = np.partition(errors, k - 1)[k - 1]
                ix = np.flatnonzero(errors < cutoff)
                if np.isfinite(cutoff): ix=np.r_[ix,np.flatnonzero(errors==cutoff)[:k-len(ix)]]  # fmt: skip # noqa: E701
                batch.collect(row, frame, n, errors[ix], times[ix])


def _scan_batches(path, generation, batches):
    active = [b for b in batches if not b.stopped()]
    if not active: return True  # fmt: skip # noqa: E701
    with closing(_reader(path)) as db:
        if db.execute("select generation from manifest").fetchone()!=(generation,): return False  # fmt: skip # noqa: E701
        for i, (_, frame) in enumerate(active[0].jobs):
            active = [b for b in active if not b.stopped()]
            if not active: break  # fmt: skip # noqa: E701
            _scan_series(db, i, frame, active)
    return True


_WAITING = {}
_QUEUE_LOCK = Lock()


def _submit_batch(path, generation, group, queries, options, frames, expired, cancel):
    task = _Batch(group, queries, options, frames, expired, cancel)
    identities = tuple((row["market_symbol_id"], frame) for row, frame in group)
    key = (path, generation, identities, _limits(options))

    def run():
        with _QUEUE_LOCK: batches = _WAITING.pop(key)  # fmt: skip # noqa: E701
        try:
            matched = _scan_batches(path, generation, batches)
            for b in batches: b.future.set_result(b.flush() if matched else None)  # fmt: skip # noqa: E701
        except Exception as exc:
            for b in batches:
                if not b.future.done(): b.future.set_exception(exc)  # fmt: skip # noqa: E701

    with _QUEUE_LOCK:
        if key in _WAITING:
            _WAITING[key].append(task)
            return task.future
        _WAITING[key] = [task]
        try: _POOL.submit(run)  # fmt: skip # noqa: E701
        except RuntimeError:
            del _WAITING[key]
            raise
    return task.future


def _schedule_batches(
    path, generation, jobs, queries, options, frames, expired, cancel
):
    completed = Future()
    batches = iter(jobs)
    leaders = np.empty(0, dtype=_LEADER)

    def advance(previous=None):
        nonlocal leaders
        try:
            if previous is not None:
                batch = previous.result()
                if batch is None:
                    completed.set_result(None)
                    return
                leaders = _trim(np.concatenate((leaders, batch)), _PER_SHARD)
            stopped = cancel.is_set() or expired()
            group = None if stopped else next(batches, None)
            if group is None:
                completed.set_result((leaders, not stopped))
                return
            work = _submit_batch(
                path,
                generation,
                group,
                queries,
                options,
                frames,
                expired,
                cancel,
            )
            work.add_done_callback(advance)
        except Exception as exc: completed.set_exception(exc)  # fmt: skip # noqa: E701

    advance()
    return completed


class BarIndexSearch:
    def __init__(self, resources, futures, frames, catalog, cutoffs):
        self.resources = resources
        self.futures = futures
        self.frames = frames
        self.catalog = catalog
        self.cutoffs = cutoffs
        self.complete = False

    def close(self): self.resources.close()  # fmt: skip

    def proposals(self):
        try:
            shards = [
                f.result(timeout=remaining_timeout_seconds(45)) for f in self.futures
            ]
            if any(s is None for s in shards): return None  # fmt: skip # noqa: E701
            self.complete = all(complete for _, complete in shards)
            leaders = np.sort(_trim(np.concatenate([rows for rows, _ in shards]), 4096))
            rows = []
            for error, market, ix, size, stamp in leaders:
                frame = self.frames[ix]
                start = PG_EPOCH + int(stamp) * US
                rows.append(
                    dict(
                        self.catalog[int(market)],
                        interval_code=frame.value,
                        window_size=int(size),
                        window_start_time=start,
                        window_end_time=start + int(size) * interval_duration(frame),
                        index_error=float(error),
                    )
                )
            return rows
        except (*_ERRORS, TimeoutError, SearchDeadlineExceeded) as exc:
            logger.warning(
                "native bar nominations unavailable",
                extra={"error_type": type(exc).__name__},
            )
            return None
        finally: self.close()  # fmt: skip # noqa: E701


def supports_measured_neighbors(feature, options):
    pattern = options.channel_pattern
    return (
        len(options.candidate_intervals) > 1
        and pattern is not None
        and pattern.measured_image
        and not feature.image_price_mask
        and pattern.weights is not None
        and pattern.weights.price_shape > 0
        and (pattern.weights.candle_shape > 0 or pattern.weights.wick > 0)
    )


def start_bar_index(root, feature, targets, options, catalog):
    """Open a complete generation; partially rebuilt shards never replace other lanes."""
    path = root / BAR_INDEX
    if not path.is_file(): return None  # fmt: skip # noqa: E701
    try:
        with closing(_reader(path)) as db:
            version, token, through = db.execute(
                "select version,generation,through from manifest"
            ).fetchone() or (None, None, None)
            if version!=VERSION: return None  # fmt: skip # noqa: E701
            generation = str(UUID(token))
            cutoff = datetime.fromisoformat(through)
            if cutoff.utcoffset() is None: return None  # fmt: skip # noqa: E701
            frames = list(dict.fromkeys(iv for _, group in targets for iv in group))
            available = {row[0] for row in db.execute("select frame from intervals")}
            if any(f.value not in available for f in frames): return None  # fmt: skip # noqa: E701
            listings = {
                j: (sym, market)
                for j, sym, market in db.execute(
                    "select id,symbol,market from listings"
                )
            }
            if any(
                listings.get(j) != (r["symbol"], r["market_type"])
                for j, r in catalog.items()
            ):
                return None
            jobs = [
                (count, catalog[j], iv)
                for iv in frames
                for j, count in db.execute(
                    "select id,bars from series where frame=?", (iv.value,)
                )
                if j in catalog and _supports_interval(catalog[j], iv.value)
            ]
        queries_by_size = {
            size: _Query(size, feature, options.channel_pattern) for size, _ in targets
        }
        queries = {
            iv: [queries_by_size[size] for size, group in targets if iv in group]
            for iv in frames
        }
        groups = [[] for _ in range(WORKERS)]
        costs = [0] * WORKERS
        for count, row, iv in sorted(jobs, key=lambda item: -item[0]):
            i = costs.index(min(costs))
            next_batch = (costs[i] + count) // _BATCH_BARS > costs[i] // _BATCH_BARS
            if not groups[i] or next_batch: groups[i].append([])  # fmt: skip # noqa: E701
            groups[i][-1].append((row, iv))
            costs[i] += count
        # Four shared workers may finish together. Reserve time for live reads,
        # ranking and counterparts against the request clock, including setup.
        stop = monotonic() + max(0, min(41, remaining_timeout_seconds(65) - 21))

        def expired(): return monotonic()>=stop  # fmt: skip

        with ExitStack() as resources:
            if not any(groups) or not _ADMISSION.acquire(blocking=False): return None  # fmt: skip # noqa: E701
            resources.callback(_ADMISSION.release)
            # Competing measured images can use the compact index immediately.
            # Keep the shared native workers available when a frame file is missing.
            alternate = (
                len(frames) > 1
                and supports_measured_neighbors(feature, options)
                and all(
                    (root / f"{iv.value}-{size}.sqlite3").is_file()
                    for size, group in targets
                    for iv in group
                )
            )
            if alternate:
                if not _MEASURED_IMAGE_SWEEP.acquire(blocking=False): return None  # fmt: skip # noqa: E701
                resources.callback(_MEASURED_IMAGE_SWEEP.release)
            cancel = Event()
            resources.callback(cancel.set)
            futures = [
                _schedule_batches(
                    path, generation, group, queries, options, frames, expired, cancel
                )
                for group in groups
                if group
            ]
            return BarIndexSearch(
                resources.pop_all(),
                futures,
                frames,
                catalog,
                {(iv, size): cutoff for size, group in targets for iv in group},
            )
    except (*_ERRORS, TypeError) as exc:
        logger.warning(
            "native bar generation unavailable",
            extra={"error_type": type(exc).__name__},
        )
        return None
