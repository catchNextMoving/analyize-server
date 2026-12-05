import sqlite3
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier, BoundedSemaphore, Event
from types import SimpleNamespace
from uuid import uuid4

import numpy as np

from app.shared.enums import CandleInterval
from app.similarity_search.adapters import native_bar_index as index
from app.similarity_search.adapters.postgres_window_index import (
    supports_native_nominations,
)
from app.similarity_search.models import ChannelPattern, RankingWeights, SearchOptions


def test_single_interval_native_search_requires_indexed_db_channels_and_an_end_date(
    tmp_path,
):
    end = datetime(2025, 1, 1, tzinfo=UTC)
    pattern = ChannelPattern(
        "weighted", ((1.0, 2.0),) * 4, RankingWeights(0.3, 0.2, 0.2, 0.2, 0.1)
    )
    options = SearchOptions(
        candidate_intervals=(CandleInterval.ONE_HOUR,),
        end_time_to=end,
        channel_pattern=pattern,
    )
    assert not supports_native_nominations(tmp_path, options)
    (tmp_path / index.BAR_INDEX).touch()
    assert supports_native_nominations(tmp_path, options)
    excluded = [
        replace(options, candidate_intervals=()),
        replace(options, end_time_to=None),
        replace(options, start_time_from=end - timedelta(days=1)),
        replace(options, channel_pattern=None),
        replace(options, channel_pattern=replace(pattern, columns=pattern.columns[:1])),
        replace(options, channel_pattern=replace(pattern, measured_image=True)),
        replace(
            options,
            channel_pattern=replace(pattern, weights=RankingWeights(1, 0, 0, 0, 0)),
        ),
    ]
    assert all(
        not supports_native_nominations(tmp_path, candidate) for candidate in excluded
    )


def test_bounded_multi_interval_native_nominations_require_measured_candles(tmp_path):
    end = datetime(2025, 1, 1, tzinfo=UTC)
    pattern = ChannelPattern(
        "weighted",
        ((1.0, 2.0),) * 4,
        RankingWeights(0.3, 0.2, 0.2, 0.2, 0.1),
        measured_image=True,
    )
    options = SearchOptions(
        candidate_intervals=(CandleInterval.ONE_HOUR, CandleInterval.FOUR_HOURS),
        start_time_from=end - timedelta(days=30),
        end_time_to=end,
        channel_pattern=pattern,
    )
    assert not supports_native_nominations(tmp_path, options)
    (tmp_path / index.BAR_INDEX).touch()
    assert supports_native_nominations(tmp_path, options)
    assert not supports_native_nominations(tmp_path, replace(options, end_time_to=None))
    assert not supports_native_nominations(
        tmp_path,
        replace(options, channel_pattern=replace(pattern, measured_image=False)),
    )


def test_concurrent_images_use_compact_files_only_with_all_target_lanes(
    tmp_path, monkeypatch
):
    frames = (CandleInterval.ONE_HOUR, CandleInterval.FOUR_HOURS)
    with closing(sqlite3.connect(tmp_path / index.BAR_INDEX)) as db:
        db.executescript(
            "create table manifest(version, generation, through);"
            "create table intervals(frame); create table listings(id, symbol, market);"
            "create table series(frame, id, bars);"
        )
        db.execute(
            "insert into manifest values(?,?,?)",
            (index.VERSION, str(uuid4()), datetime.now(UTC).isoformat()),
        )
        db.execute("insert into listings values(1,'BTCUSDT','SPOT')")
        for frame in frames:
            db.execute("insert into intervals values(?)", (frame.value,))
            db.execute("insert into series values(?,1,100)", (frame.value,))
        db.commit()
    monkeypatch.setattr(index, "_ADMISSION", BoundedSemaphore(4))
    monkeypatch.setattr(index, "_MEASURED_IMAGE_SWEEP", BoundedSemaphore(1))
    done = Future()
    done.set_result((np.empty(0, dtype=index._LEADER), True))
    monkeypatch.setattr(index, "_schedule_batches", lambda *args: done)
    feature = SimpleNamespace(window_size=24, vector=[0.5] * 96, image_price_mask=None)
    weights = RankingWeights(0.8, 0.1, 0.1, 0, 0)
    options = SearchOptions(
        candidate_intervals=frames,
        channel_pattern=ChannelPattern(
            "chart_price", ((0.5,) * 24,) * 4, weights, measured_image=True
        ),
    )
    catalog = {
        1: dict(
            exchange="BINANCE", symbol="BTCUSDT", market_type="SPOT", market_symbol_id=1
        )
    }

    def start(): return index.start_bar_index(tmp_path, feature, [(24, frames)], options, catalog)  # fmt: skip

    (tmp_path / "1h-24.sqlite3").touch()
    first, second = start(), start()
    assert first and second
    first.close()
    second.close()
    (tmp_path / "4h-24.sqlite3").touch()
    first = start()
    assert first and start() is None
    assert first.proposals() == [] and first.complete
    second = start()
    first.close()
    assert second and start() is None
    second.close()


def test_concurrent_first_readers_pin_one_generation(tmp_path):
    path = tmp_path / index.BAR_INDEX
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("pragma journal_mode=wal")
        writer.execute("create table manifest(generation text)")
        writer.execute("insert into manifest values('one')")
        writer.commit()
    gate = Barrier(4)
    held = Barrier(5)
    release = Event()

    def read():
        gate.wait(timeout=5)
        with closing(index._reader(path)) as db:
            held.wait(timeout=5)
            assert release.wait(timeout=5)
            return db.execute("select generation from manifest").fetchone()

    with ThreadPoolExecutor(max_workers=4) as pool:
        work = [pool.submit(read) for _ in range(4)]
        try:
            held.wait(timeout=5)
            with closing(sqlite3.connect(path)) as writer:
                writer.execute("update manifest set generation='two'")
                writer.commit()
        finally: release.set()  # fmt: skip # noqa: E701
        assert [f.result() for f in work] == [("one",)] * 4


def test_reader_retries_a_transient_sqlite_busy(tmp_path, monkeypatch):
    original = sqlite3.connect
    path = tmp_path / index.BAR_INDEX
    with closing(original(path)) as db: db.execute("create table marker(id integer)")  # fmt: skip # noqa: E701
    attempts = []

    class Busy:
        def execute(self, statement):
            err = sqlite3.OperationalError("database is locked")
            err.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise err

        def close(self): attempts.append("closed")  # fmt: skip

    def connect(*args, **kwargs):
        if not attempts: return Busy()  # fmt: skip # noqa: E701
        return original(*args, **kwargs)

    monkeypatch.setattr(index.sqlite3, "connect", connect)
    with closing(index._reader(path)) as reader: assert reader.execute("select count(*) from marker").fetchone()==(0,)  # fmt: skip # noqa: E701
    assert attempts == ["closed"]


def test_deadline_keeps_completed_shard_nominations(tmp_path, monkeypatch):
    path = tmp_path / index.BAR_INDEX
    token = str(uuid4())
    with closing(sqlite3.connect(path)) as db:
        db.execute("create table manifest(generation text)")
        db.execute("insert into manifest values(?)", (token,))
        db.commit()
    frame = CandleInterval.ONE_HOUR
    ended = Event()

    def series(db, i, interval, batches):
        for b in batches: b.collect(b.jobs[i][0],interval,24,np.array([.1]),np.array([1234]))  # fmt: skip # noqa: E701
        ended.set()

    monkeypatch.setattr(index, "_scan_series", series)
    jobs = [({"market_symbol_id": 10}, frame), ({"market_symbol_id": 20}, frame)]
    args = (jobs, {frame: []}, None, [frame], ended.is_set, Event())
    batch = index._Batch(*args)
    assert index._scan_batches(path, token, [batch])
    picked = batch.flush()
    assert [(r["id"], r["start"]) for r in picked] == [(10, 1234)]
    ended.clear()
    assert not index._scan_batches(path, str(uuid4()), [batch])


def test_new_requests_can_run_between_slices(monkeypatch):
    started, release = Event(), Event()
    seen = []

    def scan(path, generation, batches):
        key = batches[0].jobs[0][0]["market_symbol_id"]
        seen.append((key, len(batches)))
        if key == 1:
            started.set()
            assert release.wait(timeout=5)
        return True

    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(index, "_POOL", pool)
        monkeypatch.setattr(index, "_scan_batches", scan)

        def queue(ids):
            groups = [[({"market_symbol_id": j}, CandleInterval.ONE_HOUR)] for j in ids]
            return index._schedule_batches(
                None, None, groups, {}, SearchOptions(), [], lambda: False, Event()
            )

        first = queue([1, 3])
        assert started.wait(timeout=5)
        second = queue([2])
        third = queue([2])
        release.set()
        for work in (first, second, third):
            leaders, complete = work.result(timeout=5)
            assert complete and not len(leaders)
        assert seen == [(1, 1), (2, 2), (3, 1)]


def test_expired_shard_marks_partial_leaders_and_preserves_peer(monkeypatch):
    expired = Event()
    started, release = Event(), Event()
    seen = []
    frame = CandleInterval.ONE_HOUR
    groups = [[({"market_symbol_id": market}, frame)] for market in (10, 20)]

    def scan(path, generation, batches):
        for batch in batches:
            row, interval = batch.jobs[0]
            seen.append(row["market_symbol_id"])
            batch.collect(row, interval, 24, [0.1], [100])
        if not started.is_set():
            started.set()
            assert release.wait(timeout=5)
        return True

    with ThreadPoolExecutor(max_workers=1) as pool:
        monkeypatch.setattr(index, "_POOL", pool)
        monkeypatch.setattr(index, "_scan_batches", scan)
        first = index._schedule_batches(
            None, None, groups, {}, SearchOptions(), [frame], expired.is_set, Event()
        )
        assert started.wait(timeout=5)
        peer = index._schedule_batches(
            None, None, groups, {}, SearchOptions(), [frame], lambda: False, Event()
        )
        expired.set()
        release.set()
        partial, finished = first.result(timeout=5)
        assert not finished and list(partial["id"]) == [10]
        complete, finished = peer.result(timeout=5)
        assert finished and list(complete["id"]) == [10, 20]
    assert seen == [10, 10, 20]


def test_aligned_volatility_uses_interpolated_native_bars():
    from app.similarity_search.adapters.mixed_history_bounds import AlignedMoments

    bars = np.zeros(180, dtype=index.BARS)
    rng = np.random.default_rng(311)
    prices = 10 * np.exp(np.cumsum(rng.normal(0, 0.005, len(bars))))
    for key in index.PRICE_FIELDS: bars[key]=prices  # fmt: skip # noqa: E701
    channels = index._Channels(bars)
    alignment = AlignedMoments(72, 85)
    measured = channels.aligned_deviation(alignment)
    expected = [
        np.std(
            np.interp(np.linspace(0, 71, 85), np.arange(72), np.log(prices[i : i + 72]))
        )
        for i in range(len(prices) - 71)
    ]
    np.testing.assert_allclose(measured, expected, rtol=1e-8, atol=1e-12)
    assert channels.aligned_deviation(alignment) is measured


def test_impossible_spike_prunes_only_provably_empty_lengths():
    from types import SimpleNamespace

    from app.similarity_search.retrieval_policy import (
        candidate_window_sizes,
        eligible_window_sizes,
    )

    feature = SimpleNamespace(window_size=96)
    sizes = candidate_window_sizes(feature)
    assert (
        eligible_window_sizes(feature, SearchOptions(min_volume_spike_ratio=5000)) == ()
    )
    assert (
        eligible_window_sizes(feature, SearchOptions(min_volume_spike_ratio=sizes[0]))
        == sizes
    )
    # 4.94e-324 rounding in the average can make the observed ratio exceed n.
    quantum = np.nextafter(0.0, 1.0)
    size = 72
    peak = quantum * 90
    spike = peak / (peak / size)
    assert spike > size
    assert size in eligible_window_sizes(
        feature, SearchOptions(min_volume_spike_ratio=spike)
    )


def test_shared_reader_keeps_query_filters_sizes_and_cancellation_independent(tmp_path):
    path = tmp_path / index.BAR_INDEX
    frame = CandleInterval.FIVE_MINUTES
    step = 300_000_000
    token = str(uuid4())
    bars = np.zeros(65, dtype=index.BARS)
    bars["start"] = np.arange(65) * step + 457233
    bars["end"] = bars["start"] + step - 112
    for column in index.PRICE_FIELDS: bars[column]=np.linspace(10,11,len(bars))  # fmt: skip # noqa: E701
    bars["quote_asset_volume"] = np.r_[np.full(30, 80.0), np.full(35, 20.0)]
    bars["quote_asset_volume"][12] = np.nan
    bars = np.delete(bars, 34)
    with closing(sqlite3.connect(path)) as db:
        db.execute("create table manifest(generation text)")
        db.execute("insert into manifest values(?)", (token,))
        db.execute(
            "create table chunks(frame text,id integer,lo integer,hi integer,count integer,blob blob)"
        )
        for chunk in np.array_split(bars, 5):
            db.execute(
                "insert into chunks values('5m',1,?,?,?,?)",
                (
                    int(chunk["start"][0]),
                    int(chunk["start"][-1]),
                    len(chunk),
                    chunk.tobytes(),
                ),
            )
        db.commit()

    class Query:
        def __init__(self,n): self.size=n  # fmt: skip

        def errors(self,cols): return np.zeros(len(cols.close)-self.size+1)  # fmt: skip

    def task(n, options):
        return index._Batch(
            [({"market_symbol_id": 1}, frame)],
            {frame: [Query(n)]},
            options,
            [frame],
            lambda: False,
            Event(),
        )

    broad = task(24, SearchOptions())
    filtered = task(12, SearchOptions(min_avg_quote_volume=50))
    cancelled = task(12, SearchOptions())
    cancelled.cancel.set()
    assert index._scan_batches(path, token, [broad, filtered, cancelled])
    for batch, n, limit in ((broad, 24, None), (filtered, 12, 50)):
        wanted = set()
        for offset in range(len(bars) - n + 1):
            sample = bars[offset : offset + n]
            if np.all(np.diff(sample["start"]) == step) and (
                limit is None or sample["quote_asset_volume"].mean() >= limit
            ):
                wanted.add(int(sample["start"][0]))
        assert set(batch.flush()["start"]) == wanted
    assert len(cancelled.flush()) == 0

    lower = int(bars["start"][2]) + 1
    upper = int(bars["end"][29]) - 1
    bounded = task(
        12,
        SearchOptions(
            start_time_from=index.PG_EPOCH + timedelta(microseconds=lower),
            end_time_to=index.PG_EPOCH + timedelta(microseconds=upper),
        ),
    )
    assert index._scan_batches(path, token, [bounded])
    assert set(bounded.flush()["start"]) == set(bars["start"][3:18])


def test_equal_proxy_errors_have_stable_cutoff():
    entries = np.array(
        [
            (0.1, 2, 0, 24, 4),
            (0.2, 1, 0, 24, 3),
            (0.2, 1, 0, 24, 2),
            (0.2, 1, 0, 24, 1),
        ],
        dtype=index._LEADER,
    )
    for order in (entries, entries[::-1]):
        top = index._trim(order, 2)
        assert set(top["start"]) == {1, 4}
