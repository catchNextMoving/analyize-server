"""Measure chart extraction and missing-tail recovery against known Binance OHLCV.

Use the same DB settings and checkout as evaluate_shape_matrix.py. For a
before/after run pass --checkout separately for each engine and use unique outputs.
"""

import argparse
import json
import math
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np

STYLES = (
    "dark",
    "light",
    "hollow",
    "mono",
    "dark-volume",
    "light-volume",
    "narrow",
    "reversed",
)


def render(bars, style):
    dark = style in {"dark", "dark-volume", "narrow", "reversed"}
    hollow = style in {"hollow", "mono"}
    width = 390 if style == "narrow" else 1040
    background = (27, 24, 22) if dark else (252, 252, 252)
    image = np.full((550, width, 3), background, np.uint8)
    grid = (47, 44, 42) if dark else (228, 228, 228)
    for y in range(36,440,64): cv2.line(image,(18,y),(width-36,y),grid,1)  # fmt: skip # noqa: E701
    for x in range(30,width-28,96): cv2.line(image,(x,18),(x,430),grid,1)  # fmt: skip # noqa: E701
    low, high = math.log(min(b.low for b in bars)), math.log(max(b.high for b in bars))

    def y(price): return round(412 - 375 * (math.log(price)-low)/(high-low)) if high > low else 224  # fmt: skip # noqa: E701

    step = (width - 78) / len(bars)
    half = max(1, int(step * 0.29))
    max_volume = max(b.volume for b in bars)
    for index, bar in enumerate(bars):
        x = round(30 + step * (index + 0.5))
        up = bar.close >= bar.open
        color = (128, 175, 33) if up != (style == "reversed") else (77, 79, 223)
        if style=="mono": color=(40,40,40)  # fmt: skip # noqa: E701
        cv2.line(image, (x, y(bar.high)), (x, y(bar.low)), color, 1)
        top, bottom = sorted((y(bar.open), y(bar.close)))
        if hollow and up: cv2.rectangle(image,(x-half,top),(x+half,bottom),background,-1)  # fmt: skip # noqa: E701
        cv2.rectangle(
            image,
            (x - half, top),
            (x + half, bottom),
            color,
            1 if hollow and up else -1,
        )
        if style.endswith("-volume") and max_volume:
            cv2.rectangle(
                image,
                (x - half, 525 - round(68 * bar.volume / max_volume)),
                (x + half, 525),
                color,
                -1,
            )
    if style=="narrow": return cv2.imencode(".jpg",image,[cv2.IMWRITE_JPEG_QUALITY,72])[1].tobytes()  # fmt: skip # noqa: E701
    return cv2.imencode(".png", image)[1].tobytes()


def evaluate(extractor, connection, split):
    from evaluate_shape_matrix import IncompleteSource, read_source, visual_channels

    from app.candle_features.encoding import resample_series
    from app.candle_features.models import SUPPORTED_WINDOW_SIZES
    from app.chart_interpretation.metadata.models import ExtractedChartMetadata
    from app.shared.enums import CandleInterval

    symbol, year = {
        "discovery": ("BNBUSDT", 2025),
        "holdout": ("DOGEUSDT", 2026),
        "confirmation": ("LINKUSDT", 2024),
        "replication": ("XLMUSDT", 2023),
    }[split]
    metadata = ExtractedChartMetadata(None, None, None, [])
    # Every rendering must share a contiguous source. Pick by availability before scoring.
    anchor = datetime(year, 4, 1, tzinfo=UTC)
    for weeks_back in range(6):
        try:
            history = read_source(
                connection,
                symbol,
                "SPOT",
                CandleInterval("4h"),
                max(SUPPORTED_WINDOW_SIZES),
                anchor - timedelta(weeks=weeks_back),
            )
            break
        except IncompleteSource:
            if weeks_back == 5: raise  # fmt: skip # noqa: E701
    for count in SUPPORTED_WINDOW_SIZES:
        bars = history[-count:]
        truth, _ = visual_channels(bars)
        for style in STYLES:
            shape = extractor.extract_shape_points(metadata, render(bars, style), None)
            levels = [p.price_level for p in shape.points]
            error = (
                math.dist(truth, resample_series(levels, len(truth)))
                / math.sqrt(len(truth))
                if levels
                else None
            )
            yield dict(
                n=count,
                style=style,
                start=bars[0].open_time.isoformat(),
                end=bars[-1].close_time.isoformat(),
                usable=shape.is_usable,
                count=shape.quality.candle_count_estimate,
                selected=len(levels),
                rmse=error,
            )


class TruncatedHistory:
    """Simulate ingestion lag by returning just the actually stored prefix."""

    def __init__(self, candles): self.candles = candles  # fmt: skip

    def get_candles(self, **_request): return self.candles  # fmt: skip


def evaluate_tail(extractor, connection, split):
    from evaluate_shape_matrix import read_source

    from app.candle_features.encoding import candle_feature_points
    from app.chart_interpretation.metadata.models import ExtractedChartMetadata
    from app.contracts.search import DateRange
    from app.market_data.models import ResolvedMarketSymbol
    from app.query_preparation.assembly import _aligned_image_tail_points
    from app.query_preparation.models import ResolvedQuerySource
    from app.query_preparation.source import QuerySourceResolver
    from app.shared.enums import CandleInterval

    symbol, year = {
        "discovery": ("SOLUSDT", 2025),
        "holdout": ("LTCUSDT", 2026),
        "confirmation": ("AVAXUSDT", 2024),
        "replication": ("XLMUSDT", 2023),
    }[split]
    interval = CandleInterval("4h")
    market = ResolvedMarketSymbol(
        requested_symbol=symbol,
        symbol=symbol,
        asset_class="crypto",
        market_type="SPOT",
        exchange="BINANCE",
        base_asset=symbol.removesuffix("USDT"),
        quote_asset="USDT",
        instrument_type="spot",
        data_provider="binance",
        listing_id=None,
    )
    for count in (12, 18, 24, 30, 48, 54, 72, 86, 96, 120, 144, 180, 240, 360):
        for index in range(3):
            end = datetime(year, 3, 4, tzinfo=UTC) - timedelta(days=47 * index)
            bars = read_source(connection, symbol, "SPOT", interval, count, end)
            image = render(bars, "dark-volume" if index % 2 else "light")
            levels = [math.log(c.close) for c in bars]
            metadata = ExtractedChartMetadata(
                symbol,
                interval,
                DateRange(
                    start_time=bars[0].open_time,
                    end_time=bars[-1].open_time + timedelta(hours=4),
                ),
                [],
            )
            for missing in dict.fromkeys((1, 3, max(2, count // 8))):
                prefix = bars[:-missing]
                resolver = QuerySourceResolver(
                    market_data=TruncatedHistory(prefix),
                    image_shape_extractor=extractor,
                    db_min_coverage_ratio=0.7,
                    db_start_tolerance_intervals=2,
                )
                source = resolver.resolve(
                    metadata=metadata, market_symbol=market, image_bytes=image
                )
                row = dict(n=count, anchor=end.isoformat(), missing=missing)
                if not isinstance(source, ResolvedQuerySource):
                    yield {**row, "status": source.status.value}
                    continue
                if source.missing_tail_intervals != missing:
                    yield {**row, "status": "unexpected_source_coverage"}
                    continue
                recovered = _aligned_image_tail_points(
                    db_points=candle_feature_points(prefix),
                    image_points=source.image_points,
                    missing_tail_intervals=missing,
                )
                error = math.dist(
                    [p.price_level for p in recovered], levels[-missing:]
                ) / math.sqrt(missing)
                span = max(levels) - min(levels)
                yield {**row, "status": "ok", "error": error / span if span else error}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("image", "tail"))
    parser.add_argument(
        "split", choices=("discovery", "holdout", "confirmation", "replication")
    )
    parser.add_argument(
        "--checkout", type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.checkout.resolve()))
    from dotenv import load_dotenv

    import app
    from app.adapters.postgres import PostgresConnectionFactory
    from app.chart_interpretation.shape.chart_shape import ImageShapeExtractor
    from app.core.config import get_settings

    if Path(app.__file__).resolve().parents[1] != args.checkout.resolve(): parser.error("Selected checkout did not supply the app package")  # fmt: skip # noqa: E701
    if args.env_file: load_dotenv(args.env_file)  # fmt: skip # noqa: E701
    factory = PostgresConnectionFactory(get_settings())
    try:
        with (
            factory.connect() as connection,
            args.output.open("x", encoding="utf-8") as output,
        ):
            run = evaluate if args.kind == "image" else evaluate_tail
            for result in run(ImageShapeExtractor(),connection,args.split): print(json.dumps(result),file=output,flush=True)  # fmt: skip # noqa: E701
    finally: factory.close()  # fmt: skip # noqa: E701


if __name__=="__main__": main()  # fmt: skip # noqa: E701
