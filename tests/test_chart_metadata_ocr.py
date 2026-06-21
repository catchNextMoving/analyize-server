from datetime import datetime
from zoneinfo import ZoneInfo

from app.core.config import Settings
from app.domain.enums import CandleInterval
from app.features.chart_metadata_ocr import (
    LocalChartMetadataExtractor,
    OcrTextCandidate,
    _infer_visible_date_range,
    _interval_candidates,
    _symbol_candidates,
    _visible_time_ticks,
)
from app.services.analysis_service import _metadata_extractor


def test_local_ocr_parser_extracts_metadata_from_binance_mobile_text() -> None:
    image_height = 2340
    candidates = [
        _candidate("GUAUSDT", 0.86, 136, 116, 351, 149),
        _candidate("1D", 0.66, 396, 641, 441, 668),
        _candidate("4-12 09:00", 0.87, 3, 1710, 147, 1734),
        _candidate("2026-05-1009:00", 0.88, 270, 1712, 506, 1732),
        _candidate("2026-06-0709:00", 0.91, 632, 1712, 869, 1732),
    ]

    symbols = _symbol_candidates(candidates, image_height)
    intervals = _interval_candidates(candidates, image_height)
    ticks = _visible_time_ticks(candidates, image_height, "Asia/Seoul")
    date_range = _infer_visible_date_range(ticks, image_width=1080, interval=CandleInterval.ONE_DAY)

    assert symbols[0].text == "GUAUSDT"
    assert intervals[0].text == "1d"
    assert [tick.timestamp for tick in ticks] == [
        datetime(2026, 4, 12, 9, tzinfo=ZoneInfo("Asia/Seoul")),
        datetime(2026, 5, 10, 9, tzinfo=ZoneInfo("Asia/Seoul")),
        datetime(2026, 6, 7, 9, tzinfo=ZoneInfo("Asia/Seoul")),
    ]
    assert date_range is not None
    assert date_range.start_time == datetime(2026, 4, 12, 9, tzinfo=ZoneInfo("Asia/Seoul"))
    assert date_range.end_time == datetime(2026, 6, 21, 9, tzinfo=ZoneInfo("Asia/Seoul"))


def test_metadata_factory_supports_local_ocr_backend() -> None:
    extractor = _metadata_extractor(Settings(metadata_extractor_backend="local_ocr"))

    assert isinstance(extractor, LocalChartMetadataExtractor)


def _candidate(
    text: str,
    confidence: float,
    left: float,
    top: float,
    right: float,
    bottom: float,
) -> OcrTextCandidate:
    return OcrTextCandidate(
        text=text,
        confidence=confidence,
        box=((left, top), (right, top), (right, bottom), (left, bottom)),
    )
