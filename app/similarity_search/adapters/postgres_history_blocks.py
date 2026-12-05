"""Lossless, block-bounded PostgreSQL candle projections for native ranking."""

from datetime import timedelta

import numpy as np

from app.market_data.intervals import interval_duration
from app.similarity_search.adapters.postgres_channel_windows import _has_volume_filters

_MICROSECOND = timedelta(microseconds=1)
PRICE_FIELDS = ("open_price", "high_price", "low_price", "close_price")


class HistoryBlocks:
    def __init__(self, options):
        self.fields = (
            (*PRICE_FIELDS, "quote_asset_volume")
            if _has_volume_filters(options)
            or (
                options.channel_pattern
                and options.channel_pattern.quote_pattern is not None
            )
            else PRICE_FIELDS
        )
        self.dtype = np.dtype(
            [("start", ">i8"), ("end", ">i8"), *((f, ">f8") for f in self.fields)]
        )
        self.values_type = np.dtype([(f, ">f8") for f in self.fields])
        values = " || ".join(
            f"float8send(coalesce({f}::float8,'NaN'::float8))" for f in self.fields
        )
        # Materialized tick blocks reuse the binary64 values for conversion and
        # round-trip verification instead of repeatedly converting NUMERIC prices.
        columns = ",".join(f"{field}::float8 as {field}" for field in self.fields)
        bars = f"""select open_time,close_time,{columns} from kline_candle
                  where market_symbol_id=%s and interval_code=%s and open_time>=%s and open_time<%s
                  and close_time>open_time and close_time<current_timestamp order by open_time limit %s"""
        self.sql = f"""select string_agg(timestamptz_send(open_time)||timestamptz_send(close_time)||{values},
                  ''::bytea order by open_time) as packet from ({bars}) bars"""
        # A run preserves both the original opening and the actual close delay.
        # Gaps, microseconds and exchange changes to the bar duration start a new run.
        runs = """string_agg(int4send(position)||timestamptz_send(open_time)||
                    int8send((extract(epoch from (close_time-open_time))*1000000)::bigint),''::bytea order by open_time)
                    filter (where boundary) as runs"""
        points = f"""select *, (row_number() over w-1)::int as position,
                    (open_time is distinct from lag(open_time) over w+%s::interval
                     or (close_time-open_time) is distinct from lag(close_time-open_time) over w) as boundary
                    from ({bars}) bars window w as (order by open_time)"""
        self.compact_sql = f"select string_agg({values},''::bytea order by open_time) as prices,{runs} from ({points}) points"
        # Decimal exchange ticks often fit in int32. Test the binary64 round
        # trip for every price. A single exception keeps the entire block raw.
        scales = " ".join(
            f"when max(high_price)<{2_000_000_000 // 10**power} then {10**power}"
            for power in range(9, -1, -1)
        )
        codes = ", ".join(
            f"case when {f}::float8 between 0 and 2e9::float8/factor then round({f}::float8*factor)::int end as i_{f}"
            for f in PRICE_FIELDS
        )
        exact = " and ".join(
            f"i_{f} is not null and i_{f}::float8/factor={f}::float8"
            for f in PRICE_FIELDS
        )
        packed = " || ".join(f"int4send(i_{f})" for f in PRICE_FIELDS)
        if "quote_asset_volume" in self.fields: packed+=" || float8send(coalesce(quote_asset_volume::float8,'NaN'::float8))"  # fmt: skip # noqa: E701
        self.tick_type = np.dtype(
            [(f, ">i4") for f in PRICE_FIELDS] + [(f, ">f8") for f in self.fields[4:]]
        )
        self.tick_sql = f"""with points as materialized ({points}),
            scale as (select (case {scales} else 1 end)::float8 factor from points),
            codes as materialized (select points.*,factor,{codes} from points cross join scale)
            select case when bool_and({exact}) then min(factor) end as factor,
                case when bool_and({exact}) then string_agg({packed},''::bytea order by open_time)
                else string_agg({values},''::bytea order by open_time) end as prices,{runs} from codes"""
        # In dense ranges the primary key makes opens unique. Grid alignment and
        # the inclusive endpoint span then prove that every opening is present.
        dense = """min(close_time-open_time)=max(close_time-open_time)
                and max(open_time)-min(open_time)=(count(*)-1)*%s::interval
                and bool_and(date_bin(%s::interval,open_time,%s::timestamptz)=open_time)"""
        run = """int4send(0)||timestamptz_send(min(open_time))||
                int8send((extract(epoch from min(close_time-open_time))*1000000)::bigint) as runs"""
        self.dense_sql = f"""with bars as ({bars}) select {run},case when {dense}
                then string_agg({values},''::bytea order by open_time) end as prices from bars"""
        self.dense_tick_sql = f"""with bars as materialized ({bars}),
                scale as (select (case {scales} else 1 end)::float8 factor from bars),
                codes as materialized (select bars.*,factor,{codes} from bars cross join scale)
                select {run},min(factor) as factor,case when {dense} and bool_and({exact})
                then string_agg({packed},''::bytea order by open_time) end as prices from codes"""
        self.prefer_dense = False
        self.compact = False
        self.ticks = False
        self.bytes_read = 0

    def read(self, db, row, lo, hi, limit):
        params = (row["market_symbol_id"], row["interval_code"], lo, hi, limit + 1)
        if not self.compact:
            packet = (
                db.execute(self.sql, params, binary=True).fetchone()["packet"] or b""
            )
            self.bytes_read += len(packet)
            return np.frombuffer(packet, dtype=self.dtype)
        step = interval_duration(row["interval_code"])
        raw = None
        if self.prefer_dense:
            raw = db.execute(
                self.dense_tick_sql if self.ticks else self.dense_sql,
                (*params, step, step, row["first_open"]),
                binary=True,
            ).fetchone()
            if raw["runs"] and raw["prices"] is None:
                self.bytes_read += len(raw["runs"])
                raw = None
        if raw is None:
            raw = db.execute(
                self.tick_sql if self.ticks else self.compact_sql,
                (step, *params),
                binary=True,
            ).fetchone()
        prices, runs = raw["prices"] or b"", raw["runs"] or b""
        self.bytes_read += len(prices) + len(runs)
        factor = raw.get("factor")
        values = np.frombuffer(
            prices, dtype=self.tick_type if factor else self.values_type
        )
        groups = np.frombuffer(
            runs, dtype=[("first", ">i4"), ("open", ">i8"), ("duration", ">i8")]
        )
        data = np.empty(len(values), dtype=self.dtype)
        lengths = np.diff(np.r_[groups["first"], len(data)])
        step_us = step // _MICROSECOND
        origins = groups["open"] - groups["first"].astype(np.int64) * step_us
        data["start"] = np.arange(len(data), dtype=np.int64) * step_us + np.repeat(
            origins, lengths
        )
        data["end"] = data["start"] + np.repeat(groups["duration"], lengths)
        for field in self.fields:
            data[field] = (
                values[field] / factor
                if factor and field in PRICE_FIELDS
                else values[field]
            )
        return data
