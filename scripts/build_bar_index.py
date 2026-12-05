"""Publish a compact all-timeframe native candle source for broad Binance nominations."""

import argparse
import sqlite3
import sys
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.adapters.postgres import PostgresConnectionFactory
from app.core.config import get_settings
from app.shared.enums import CandleInterval
from app.similarity_search.adapters.native_bar_index import (
    BAR_INDEX,
    BARS,
    BLOCK_SIZE,
    FIELDS,
    PG_EPOCH,
    US,
    VERSION,
)
from app.similarity_search.adapters.postgres_bounded_windows import (
    _supports_interval,
    history_ranges,
)
from app.similarity_search.adapters.postgres_projected_windows import _projected_columns
from app.similarity_search.models import SearchOptions

_SCHEMA = (
    "create table if not exists manifest(version integer,generation text,through text)",
    "create table if not exists listings(id integer primary key,symbol text,market text)",
    "create table if not exists intervals(frame text primary key)",
    "create table if not exists series(frame text,id integer,bars integer,primary key(frame,id)) without rowid",
    "create table if not exists chunks(frame text,id integer,lo integer,hi integer,count integer,blob blob,source_hash blob,primary key(frame,id,lo)) without rowid",
)
_VALUES = "||".join(
    f"float8send(coalesce({key}::float8,'NaN'::float8))" for key in FIELDS
)
_SQL = f"""select string_agg(timestamptz_send(open_time)||timestamptz_send(close_time)||{_VALUES},''::bytea order by open_time) packet,
         max(open_time) last_open from (
            select open_time,close_time,{",".join(FIELDS)} from kline_candle
            where market_symbol_id=%s and interval_code=%s and open_time>%s and open_time<%s and close_time<=%s
            and close_time>open_time and close_time<current_timestamp order by open_time limit %s
         ) bars"""


def publish(connection, root, through=None):
    if through is not None and through.utcoffset() is None: raise ValueError("cutoff must include a time zone")  # fmt: skip # noqa: E701
    root.mkdir(parents=True, exist_ok=True)
    connection.raw_connection.execute(
        "set transaction isolation level repeatable read, read only"
    )
    now = connection.execute("select current_timestamp as now").fetchone()["now"]
    cutoff = min(through, now) if through else now
    with closing(sqlite3.connect(root / BAR_INDEX, timeout=5)) as db:
        db.execute("pragma journal_mode=wal")
        db.execute("begin immediate")
        for statement in _SCHEMA: db.execute(statement)  # fmt: skip # noqa: E701
        previous = {
            (iv, j, lo): digest
            for iv, j, lo, digest in db.execute(
                "select frame,id,lo,source_hash from chunks"
            )
        }
        for table in ("listings","series","intervals","manifest"): db.execute(f"delete from {table}")  # fmt: skip # noqa: E701
        listings = connection.execute(
            "select id,symbol,market_type from market_symbol where exchange='BINANCE' and asset_class='crypto' and market_type in ('SPOT','USD_M_FUTURES')"
        ).fetchall()
        catalog = {r["id"] for r in listings}
        db.executemany(
            "insert into listings values(?,?,?)",
            ((r["id"], r["symbol"], r["market_type"]) for r in listings),
        )
        options = SearchOptions(
            end_time_to=cutoff, market_types=("SPOT", "USD_M_FUTURES")
        )
        for iv in CandleInterval:
            for row in history_ranges(connection, options, [iv.value]):
                j = row["market_symbol_id"]
                if j not in catalog or not _supports_interval(row,iv.value): continue  # fmt: skip # noqa: E701
                after = "-infinity"
                total = 0
                while True:
                    group = connection.execute(
                        _SQL,
                        (j, iv.value, after, cutoff, cutoff, BLOCK_SIZE),
                        binary=True,
                    ).fetchone()
                    blob = group["packet"] or b""
                    if not blob: break  # fmt: skip # noqa: E701
                    data = np.frombuffer(blob, dtype=BARS)
                    count = len(data)
                    _projected_columns(data, FIELDS, False, True, 4, True)
                    if np.any(np.diff(data["start"])<=0): raise ValueError("unordered native candles")  # fmt: skip # noqa: E701
                    lo = int(data["start"][0])
                    # Last opening, not the last close, limits the first block
                    # read. The reader carries the required trailing bars forward.
                    hi = (group["last_open"] - PG_EPOCH) // US
                    key = (iv.value, j, lo)
                    digest = sha256(blob).digest()
                    if previous.pop(key,None)!=digest: db.execute("insert or replace into chunks values(?,?,?,?,?,?,?)",(*key,hi,count,blob,digest))  # fmt: skip # noqa: E701
                    total += count
                    if count<BLOCK_SIZE: break  # fmt: skip # noqa: E701
                    after = group["last_open"]
                if total: db.execute("insert into series values(?,?,?)",(iv.value,j,total))  # fmt: skip # noqa: E701
            db.execute("insert into intervals values(?)", (iv.value,))
        db.executemany("delete from chunks where frame=? and id=? and lo=?", previous)
        db.execute(
            "insert into manifest values(?,?,?)",
            (VERSION, str(uuid4()), cutoff.isoformat()),
        )
        db.commit()
        return db.execute("select coalesce(sum(bars),0) from series").fetchone()[
            0
        ], cutoff


def main():
    from datetime import datetime

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--through", type=datetime.fromisoformat)
    args = parser.parse_args()
    settings = get_settings()
    root = args.root or Path(settings.search_window_index_root)
    factory = PostgresConnectionFactory(settings)
    try:
        with factory.connect() as connection: count,cutoff=publish(connection,root,args.through)  # fmt: skip # noqa: E701
        print(
            f"{count:,} closed candles through {cutoff.isoformat()} in {root / BAR_INDEX}"
        )
    finally: factory.close()  # fmt: skip # noqa: E701


if __name__=="__main__": main()  # fmt: skip # noqa: E701
