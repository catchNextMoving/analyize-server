"""Refresh native Binance window indexes from a repeatable snapshot of the closed candles."""

import argparse
import sqlite3
import sys
from contextlib import ExitStack, closing
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.adapters.postgres import PostgresConnectionFactory
from app.candle_features.models import SUPPORTED_WINDOW_SIZES
from app.core.config import get_settings
from app.market_data.intervals import interval_duration
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.window_index_features import (
    BAR_TYPE,
    INDEX_VERSION,
    MAX_CHUNK_WINDOWS,
    encode_details,
    encode_windows,
)
from app.similarity_search.adapters.window_index_pages import PAGE_BOUNDS, store_pages
from app.similarity_search.policy import is_supported_short_interval_market

_BATCH = MAX_CHUNK_WINDOWS
_SQL = """select string_agg(int8send((extract(epoch from open_time)*1000000)::bigint) ||
    int8send((extract(epoch from close_time)*1000000)::bigint) ||
    float8send(open_price::float8) || float8send(high_price::float8) ||
    float8send(low_price::float8) || float8send(close_price::float8) ||
    float8send(coalesce(quote_asset_volume::float8,'NaN'::float8)), ''::bytea order by open_time) as payload,
    max(open_time) as last_open from
    (select open_time,close_time,open_price,high_price,low_price,close_price,quote_asset_volume
     from kline_candle where market_symbol_id=%s and interval_code=%s and open_time>%s
     and open_time<%s and close_time<=%s and close_time>open_time and close_time<current_timestamp
     order by open_time limit %s) candles"""


def _manifest(db):
    tables = db.execute(
        "select count(*) from sqlite_schema where type='table' and name in ('pages','chunks','details','listings','manifest')"
    ).fetchone()[0]
    if tables != 5: return None  # fmt: skip # noqa: E701
    return db.execute("select version,interval,size,through from manifest").fetchone()


def _open_generation(stack, root, interval, size, force):
    db = stack.enter_context(
        closing(sqlite3.connect(root / f"{interval.value}-{size}.sqlite3", timeout=5))
    )
    db.execute("pragma page_size=16384")
    db.execute("pragma journal_mode=wal")
    db.execute("begin immediate")
    columns = {row[1] for row in db.execute("pragma table_info(chunks)")}
    if not force and "source_sha256" in columns:
        manifest = _manifest(db)
        if manifest and manifest[:3] == (INDEX_VERSION, interval.value, size): return db  # fmt: skip # noqa: E701
    for table in ("pages","details","chunks","empty_chunks","listings","manifest"): db.execute(f"drop table if exists {table}")  # fmt: skip # noqa: E701
    db.execute(
        "create table manifest (version integer, interval text, size integer, through text, snapshot text)"
    )
    db.execute(
        "create table listings (id integer primary key, symbol text, market text)"
    )
    db.execute(
        "create table chunks (id integer, first integer, last integer, count integer, payload blob, source_sha256 blob not null, primary key(id,first)) without rowid"
    )
    db.execute("create table pages(id integer primary key, payload blob not null)")
    db.execute(
        "create table details (id integer, first integer, bars blob, primary key(id,first)) without rowid"
    )
    return db


class _Generation:
    def __init__(self, db):
        self.db = db
        # A sufficiently long batch can still have no contiguous window. Keep
        # its source fingerprint so unchanged gaps do not require re-encoding.
        db.execute(
            "create table if not exists empty_chunks (id integer, source_sha256 blob, primary key(id,source_sha256)) without rowid"
        )
        self.obsolete_empty = set(
            db.execute("select id,source_sha256 from empty_chunks")
        )
        self.previous = {}
        self.obsolete = set()
        for market_id, first, count, digest in db.execute(
            "select id,first,count,source_sha256 from chunks"
        ):
            self.previous[market_id, digest] = first, count
            self.obsolete.add((market_id, first))
        db.execute("delete from listings")

    def discard(self, key):
        (payload,) = self.db.execute(
            "select payload from chunks where id=? and first=?", key
        ).fetchone()
        pages = np.frombuffer(payload, dtype=PAGE_BOUNDS)["page"]
        self.db.executemany(
            "delete from pages where id=?", ((int(page),) for page in pages)
        )
        self.db.execute("delete from details where id=? and first=?", key)
        self.db.execute("delete from chunks where id=? and first=?", key)

    def store(self, market_id, bars, size, step):
        # Includes the length-specific overlap with the previous batch and all
        # seven fixed-width source fields, including timestamps and missing volume.
        if len(bars) < size: return 0  # fmt: skip # noqa: E701
        digest = sha256(bars).digest()
        fingerprint = market_id, digest
        if fingerprint in self.obsolete_empty:
            self.obsolete_empty.remove(fingerprint)
            return 0
        saved = self.previous.get(fingerprint)
        if saved is not None:
            first, count = saved
            self.obsolete.remove((market_id, first))
            return count
        windows = encode_windows(bars, size, step)
        if not len(windows):
            self.db.execute("insert into empty_chunks values(?,?)", fingerprint)
            return 0
        first = int(windows["start"][0])
        key = market_id, first
        if key in self.obsolete:
            self.discard(key)
            self.obsolete.remove(key)
        payload, offsets = encode_details(bars, windows["start"])
        bounds = store_pages(self.db, windows, np.frombuffer(offsets, dtype="<u2"))
        self.db.execute(
            "insert into chunks values(?,?,?,?,?,?)",
            (market_id, first, int(windows["start"][-1]), len(windows), bounds, digest),
        )
        self.db.execute(
            "insert into details values(?,?,?)", (market_id, first, payload)
        )
        return len(windows)

    def publish(self, interval, size, cutoff, now):
        for key in self.obsolete: self.discard(key)  # fmt: skip # noqa: E701
        self.db.executemany(
            "delete from empty_chunks where id=? and source_sha256=?",
            self.obsolete_empty,
        )
        self.db.execute("delete from manifest")
        self.db.execute(
            "insert into manifest values(?,?,?,?,?)",
            (INDEX_VERSION, interval.value, size, cutoff.isoformat(), now.isoformat()),
        )
        self.db.commit()


def rebuild_sizes(connection, root, interval, sizes, through=None, *, force=False):
    sizes = sorted(set(sizes))
    if not sizes or any(n not in SUPPORTED_WINDOW_SIZES for n in sizes): raise ValueError("unsupported native window size")  # fmt: skip # noqa: E701
    if through is not None and (through.tzinfo is None or through.utcoffset() is None): raise ValueError("cutoff must include a time zone")  # fmt: skip # noqa: E701
    root.mkdir(parents=True, exist_ok=True)
    # A stable lock order lets overlapping builders safely refresh several
    # lengths. Each file is independently atomic and uses the same source snapshot.
    with ExitStack() as stack:
        writers = {
            n: _Generation(_open_generation(stack, root, interval, n, force))
            for n in sizes
        }
        connection.raw_connection.execute(
            "set transaction isolation level repeatable read, read only"
        )
        now = connection.execute("select current_timestamp as now").fetchone()["now"]
        cutoff = min(through, now) if through is not None else now
        listings = connection.execute(
            "select id,symbol,market_type from market_symbol where exchange='BINANCE' and market_type in ('SPOT','USD_M_FUTURES') and asset_class='crypto' order by id"
        ).fetchall()
        step = interval_duration(interval) // timedelta(microseconds=1)
        totals = dict.fromkeys(sizes, 0)
        for row in listings:
            if not is_supported_short_interval_market(interval=interval,exchange="BINANCE",symbol=row["symbol"],market_type=row["market_type"]): continue  # fmt: skip # noqa: E701
            after = "-infinity"
            tail = np.empty(0, dtype=BAR_TYPE)
            counts = dict.fromkeys(sizes, 0)
            while True:
                batch = connection.execute(
                    _SQL, (row["id"], interval.value, after, cutoff, cutoff, _BATCH)
                ).fetchone()
                raw = np.frombuffer(batch["payload"] or b"", dtype=BAR_TYPE)
                if not len(raw): break  # fmt: skip # noqa: E701
                bars = np.concatenate((tail, raw), dtype=BAR_TYPE)
                for n, writer in writers.items():
                    # Only windows ending in this new batch are eligible for publication.
                    first = max(0, len(tail) - n + 1)
                    counts[n] += writer.store(row["id"], bars[first:], n, step)
                if len(raw)<_BATCH: break  # fmt: skip # noqa: E701
                after = batch["last_open"]
                tail = bars[-(sizes[-1] - 1) :].copy()
            for n, count in counts.items():
                if count: writers[n].db.execute("insert into listings values(?,?,?)", (row["id"],row["symbol"],row["market_type"]))  # fmt: skip # noqa: E701
                totals[n] += count
        for n, writer in writers.items(): writer.publish(interval, n, cutoff, now)  # fmt: skip # noqa: E701
        return totals, cutoff


def rebuild(connection, root, interval, size, through=None):
    totals, cutoff = rebuild_sizes(connection, root, interval, [size], through)
    return totals[size], cutoff


def _current_format(root, interval, size, through):
    path = root / f"{interval.value}-{size}.sqlite3"
    if not path.is_file(): return False  # fmt: skip # noqa: E701
    try:
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            row = _manifest(db)
        if not row or row[:3] != (INDEX_VERSION, interval.value, size): return False  # fmt: skip # noqa: E701
        published = datetime.fromisoformat(row[3])
        return published.utcoffset() is not None and (
            through is None or published == through
        )
    except (sqlite3.Error,TypeError,ValueError): return False  # fmt: skip # noqa: E701


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval", choices=[iv.value for iv in CandleInterval])
    parser.add_argument("--size", type=int, choices=SUPPORTED_WINDOW_SIZES)
    parser.add_argument(
        "--all",
        action="store_true",
        help="Build all supported lengths for every interval, or for --interval.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--rebuild",
        action="store_true",
        help="Re-encode every window even if the source candles match the last build.",
    )
    mode.add_argument(
        "--missing-only",
        action="store_true",
        help="Skip compatible complete files; use without this flag to refresh changed candles.",
    )
    parser.add_argument(
        "--through",
        type=datetime.fromisoformat,
        help="Inclusive last candle close (ISO 8601 with offset). Defaults to database time.",
    )
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    if args.all and args.size is not None: parser.error("--all and --size are mutually exclusive")  # fmt: skip # noqa: E701
    if not args.all and (not args.interval or args.size is None): parser.error("supply --interval and --size, or use --all")  # fmt: skip # noqa: E701
    if args.through is not None and args.through.utcoffset() is None: parser.error("--through requires a UTC offset")  # fmt: skip # noqa: E701
    settings = get_settings()
    factory = PostgresConnectionFactory(settings)
    root = args.root or Path(settings.search_window_index_root)
    try:
        for interval in (
            [CandleInterval(args.interval)] if args.interval else CandleInterval
        ):
            sizes = SUPPORTED_WINDOW_SIZES if args.all else (args.size,)
            pending = [
                n
                for n in sizes
                if not args.missing_only
                or not _current_format(root, interval, n, args.through)
            ]
            if not pending: continue  # fmt: skip # noqa: E701
            with factory.connect() as connection:
                totals, through = rebuild_sizes(
                    connection,
                    root,
                    interval,
                    pending,
                    args.through,
                    force=args.rebuild,
                )
            for n, count in totals.items(): print(f"{count:,} windows through {through.isoformat()} in {root / f'{interval.value}-{n}.sqlite3'}",flush=True)  # fmt: skip # noqa: E701
    finally: factory.close()  # fmt: skip # noqa: E701


if __name__=="__main__": main()  # fmt: skip # noqa: E701
