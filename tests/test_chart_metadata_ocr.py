from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import app.chart_interpretation.metadata.chart_metadata_ocr as chart_metadata_ocr
import app.chart_interpretation.metadata.chart_ocr_debug as chart_ocr_debug
from app.application.bootstrap import _metadata_extractor
from app.chart_interpretation.adapters.openai_metadata import (
    OpenAIChartMetadataExtractor,
)
from app.chart_interpretation.metadata.chart_layout_recognition import (
    selected_mobile_timeframe_candidate,
)
from app.chart_interpretation.metadata.chart_metadata_ocr import (
    LocalChartMetadataExtractor,
    LocalMetadataExtraction,
    extract_local_chart_metadata,
)
from app.chart_interpretation.metadata.chart_metadata_types import (
    OcrTextCandidate,
    ParsedTimeTick,
)
from app.chart_interpretation.metadata.chart_ocr_candidates import (
    candle_count_badge_hint,
    classify_instrument,
    interval_candidates,
    qualified_title_exchange,
    symbol_candidates,
)
from app.chart_interpretation.metadata.chart_ocr_candidates import (
    parse_interval as parse_ocr_interval,
)
from app.chart_interpretation.metadata.chart_time_axis import (
    candle_grid_date_range,
    clipped_time_tick,
    infer_interval_from_date_range_and_candle_count,
    infer_visible_date_range,
    looks_like_time_tick,
    visible_time_ticks,
)
from app.contracts.search import AnalysisSearchRequest, DateRange
from app.core.config import Settings
from app.shared.enums import CandleInterval, ProductForm

_LOCAL_CHART_REGRESSION_EXPECTATIONS = {
    "test4.jpg": ("LABUSDT", CandleInterval.ONE_DAY),
    "test5.jpg": ("VELVETUSDT", CandleInterval.FOUR_HOURS),
    "test6.jpg": ("SYNUSDT", CandleInterval.FOUR_HOURS),
    "testImg1.jpg": ("GUAUSDT", CandleInterval.ONE_DAY),
    "testImg100kb.jpg": ("GUAUSDT", CandleInterval.ONE_DAY),
    "testImg200kb.jpg": ("GUAUSDT", CandleInterval.ONE_DAY),
    "testImg2.png": (None, None),
    "testImg3.jpg": ("SYNUSDT", CandleInterval.ONE_DAY),
    "testImg7.jpg": ("TACUSDT", CandleInterval.ONE_HOUR),
}


@pytest.fixture(scope="module")
def local_chart_regression_results():
    pytest.importorskip("rapidocr")
    paths = {
        name: Path("testImg") / name for name in _LOCAL_CHART_REGRESSION_EXPECTATIONS
    }
    missing = [str(path) for path in paths.values() if not path.exists()]
    if missing:
        pytest.skip(f"local chart regression images are not available: {missing}")
    return {
        name: extract_local_chart_metadata(path.read_bytes())
        for name, path in paths.items()
    }


@pytest.mark.parametrize(
    ("label", "symbol"),
    [
        ("1000LUNCUSDT", "1000LUNCUSDT"),
        ("LUNA2 USDT", "LUNA2USDT"),
        ("1INCHUSDT Perp", "1INCHUSDT"),
        ("wusdt", "WUSDT"),
        ("250 USDT", None),
        ("250USDT", None),
        ("2e5USDT", None),
        ("PRICE 250 USDT", None),
        ("15M USDT", None),
    ],
)
def test_ocr_accepts_explicit_trading_pairs_without_reinterpreting_quantities(
    label, symbol
):
    rows = symbol_candidates([_candidate(label, 0.98, 20, 10, 130, 32)], 640)
    assert [row.text for row in rows] == ([symbol] if symbol else [])


@pytest.mark.parametrize(
    "label,expected",
    [
        ("BYBIT:1INCH/USDT", ("1INCHUSDT", "BYBIT")),
        ("OKX: 1000LUNC-USDT", ("1000LUNCUSDT", "OKX")),
        ("BINANCE：W / USDT", ("WUSDT", "BINANCE")),
        ("w-usdt", ("WUSDT", None)),
        ("KRAKEN:WUSDT", ("WUSDT", "KRAKEN")),
        ("KRAKEN:W/USDT", ("WUSDT", "KRAKEN")),
        ("25 / USDT", None),
        ("2E5-USDT", None),
        ("15m / USDT", None),
        ("VOLUME/USDT", None),
        ("PnL / USDT", None),
        ("15%/USDT", None),
        ("Index W / USDT - BTCUSDT", None),
        ("Watchlist BTC/USDT", None),
        (":BTC/USDT", None),
        ("BTC/USDT + ETH/USDT", None),
    ],
)
def test_complete_pair_title_preserves_the_venue_and_rejects_non_pair_labels(
    label, expected
):
    boxes = [_candidate(label, 0.97, 18, 12, 260, 52)]
    symbols = symbol_candidates(boxes, 720, 900)
    observed = (
        (symbols[0].text, qualified_title_exchange(boxes, symbols, (720, 900)))
        if symbols
        else None
    )
    assert observed == expected


@pytest.mark.parametrize("label", ["BYBIT:BTCUSDT", "BTC/USDT"])
def test_qualified_and_separated_sidebar_pairs_do_not_identify_the_chart(label):
    boxes = [_candidate(label, 0.99, 610, 20, 800, 52)]
    assert symbol_candidates(boxes, 720, 900) == []


@pytest.mark.parametrize("caption", ["Compare:", "Watchlist", "관심종목", "BYBIT:"])
def test_separate_title_prefix_prevents_binding_an_unrelated_pair(caption):
    pair = _candidate("BAT / USDT", 0.96, 158, 8, 307, 37)
    prefix = _candidate(caption, 0.99, 12, 10, 130, 39)
    other_row = _candidate(caption, 0.99, 12, 70, 130, 99)
    assert symbol_candidates([pair, prefix], 456, 900) == []
    assert [r.text for r in symbol_candidates([other_row, pair], 456, 900)] == [
        "BATUSDT"
    ]


def test_candle_count_badge_hint_reads_chart_top_right_counter() -> None:
    np = pytest.importorskip("numpy")
    image = np.zeros((1404, 648, 3), dtype=np.uint8)
    candidates = [
        _candidate("243", 0.64, 594, 448, 634, 471),
        _candidate("88", 0.95, 590, 360, 632, 402),
        _candidate("28000", 0.95, 558, 497, 622, 518),
        _candidate("2026", 0.90, 550, 1170, 610, 1190),
    ]

    count = candle_count_badge_hint(candidates, image)

    assert count == 243


def test_binance_square_price_axis_badge_is_not_a_candle_count() -> None:
    np = pytest.importorskip("numpy")
    image = np.zeros((2340, 1080, 3), dtype=np.uint8)
    candidates = [
        _candidate("88", 0.58, 996, 633, 1042, 675),
    ]

    assert candle_count_badge_hint(candidates, image) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("5m", CandleInterval.FIVE_MINUTES),
        ("15분", CandleInterval.FIFTEEN_MINUTES),
        ("30분봉", CandleInterval.THIRTY_MINUTES),
    ],
)
def test_local_ocr_parser_supports_short_intervals(text, expected) -> None:
    assert parse_ocr_interval(text) == expected


@pytest.mark.local_regression
@pytest.mark.skipif(
    not Path("testImg/stock_test1.jpg").exists(),
    reason="local stock chart regression image is not available",
)
def test_local_stock_chart_ocr_reads_243_candle_badge() -> None:
    pytest.importorskip("rapidocr")

    result = extract_local_chart_metadata(Path("testImg/stock_test1.jpg").read_bytes())

    assert result.candle_count_hint == 243


@pytest.mark.local_regression
@pytest.mark.parametrize(
    ("image_name", "expected_symbol", "expected_interval"),
    [
        (name, expected[0], expected[1])
        for name, expected in _LOCAL_CHART_REGRESSION_EXPECTATIONS.items()
    ],
)
def test_local_chart_metadata_regressions(
    image_name,
    expected_symbol,
    expected_interval,
    local_chart_regression_results,
) -> None:
    result = local_chart_regression_results[image_name]

    assert result.symbol == expected_symbol
    assert result.interval == expected_interval


@pytest.mark.local_regression
def test_binance_volume_axis_labels_are_excluded_from_time_ticks(
    local_chart_regression_results,
) -> None:
    for image_name in ("test4.jpg", "testImg3.jpg"):
        raw_ticks = [
            tick.raw_text
            for tick in local_chart_regression_results[image_name].visible_time_ticks
        ]
        assert not any(
            text.upper().endswith(("K", "M", "B", "T")) for text in raw_ticks
        )


@pytest.mark.local_regression
def test_lab_daily_date_range_ignores_volume_axis_value(
    local_chart_regression_results,
) -> None:
    result = local_chart_regression_results["test4.jpg"]

    assert result.date_range is not None
    assert result.date_range.end_time < datetime(
        2026,
        7,
        1,
        tzinfo=ZoneInfo("Asia/Seoul"),
    )


def test_local_ocr_parser_extracts_metadata_from_binance_mobile_text() -> None:
    image_height = 2340
    candidates = [
        _candidate("GUAUSDT", 0.86, 136, 116, 351, 149),
        _candidate("1D", 0.66, 396, 641, 441, 668),
        _candidate("4-12 09:00", 0.87, 3, 1710, 147, 1734),
        _candidate("2026-05-1009:00", 0.88, 270, 1712, 506, 1732),
        _candidate("2026-06-0709:00", 0.91, 632, 1712, 869, 1732),
    ]

    symbols = symbol_candidates(candidates, image_height)
    intervals = interval_candidates(candidates, image_height)
    ticks = visible_time_ticks(candidates, image_height, "Asia/Seoul")
    date_range = infer_visible_date_range(
        ticks, image_width=1080, interval=CandleInterval.ONE_DAY
    )

    assert symbols[0].text == "GUAUSDT"
    assert intervals[0].text == "1d"
    assert [tick.timestamp for tick in ticks] == [
        datetime(2026, 4, 12, 9, tzinfo=ZoneInfo("Asia/Seoul")),
        datetime(2026, 5, 10, 9, tzinfo=ZoneInfo("Asia/Seoul")),
        datetime(2026, 6, 7, 9, tzinfo=ZoneInfo("Asia/Seoul")),
    ]
    assert date_range is not None
    assert date_range.start_time == datetime(
        2026, 4, 12, 9, tzinfo=ZoneInfo("Asia/Seoul")
    )
    assert date_range.end_time == datetime(
        2026, 6, 21, 9, tzinfo=ZoneInfo("Asia/Seoul")
    )


def test_symbol_parser_extracts_symbol_from_combined_market_label() -> None:
    candidates = [_candidate("GUAUSDT Perp", 0.99, 136, 116, 351, 149)]

    symbols = symbol_candidates(candidates, image_height=2340)

    assert [candidate.text for candidate in symbols] == ["GUAUSDT"]


def test_local_ocr_parser_extracts_bottom_year_axis_ticks() -> None:
    image_height = 1756
    candidates = [
        _candidate("2017-08-01", 0.83, 140, 1710, 260, 1734),
        _candidate("2018", 0.68, 260, 1710, 314, 1735),
        _candidate("2019", 0.75, 455, 1710, 510, 1735),
        _candidate("2020", 0.80, 655, 1710, 709, 1735),
        _candidate("2026", 0.60, 1848, 1710, 1901, 1735),
        _candidate("2027", 0.60, 2048, 1710, 2099, 1735),
    ]

    ticks = visible_time_ticks(candidates, image_height, "Asia/Seoul")
    date_range = infer_visible_date_range(ticks, image_width=2236)

    assert [tick.timestamp.year for tick in ticks] == [
        2017,
        2018,
        2019,
        2020,
        2026,
        2027,
    ]
    assert date_range is not None
    assert date_range.start_time.astimezone(ZoneInfo("Asia/Seoul")).year == 2017
    assert date_range.end_time.astimezone(ZoneInfo("Asia/Seoul")).year == 2027


def test_visible_date_range_ends_after_last_detected_candle_instead_of_chart_boundary() -> (
    None
):
    timezone = ZoneInfo("Asia/Seoul")
    ticks = [
        _parsed_tick(
            "2026-06-30 12:00", datetime(2026, 6, 30, 12, tzinfo=timezone), 377.0
        ),
        _parsed_tick(
            "2026-07-01 21:00", datetime(2026, 7, 1, 21, tzinfo=timezone), 735.5
        ),
    ]

    date_range = infer_visible_date_range(
        ticks,
        image_width=1080,
        interval=CandleInterval.ONE_HOUR,
        last_candle_x=735.5,
    )

    assert date_range is not None
    assert date_range.end_time == datetime(2026, 7, 1, 22, tzinfo=timezone)


def test_visible_date_range_rejects_last_candle_left_of_rightmost_time_tick() -> None:
    timezone = ZoneInfo("Asia/Seoul")
    ticks = [
        _parsed_tick(
            "2026-06-13 05:00", datetime(2026, 6, 13, 5, tzinfo=timezone), 293.0
        ),
        _parsed_tick(
            "2026-06-24 17:00", datetime(2026, 6, 24, 17, tzinfo=timezone), 655.0
        ),
    ]

    date_range = infer_visible_date_range(
        ticks,
        image_width=1080,
        interval=CandleInterval.FOUR_HOURS,
        last_candle_x=570.0,
    )

    assert date_range is not None
    assert date_range.end_time > datetime(2026, 6, 24, 17, tzinfo=timezone)


@pytest.mark.parametrize("offset", [-2.0, 0.0, 2.0])
def test_printed_dates_align_with_observed_candle_slots(offset):
    zone = ZoneInfo("Asia/Seoul")
    ticks = [
        _parsed_tick(
            "2026-06-17 21:00", datetime(2026, 6, 17, 21, tzinfo=zone), 104.0 + offset
        ),
        _parsed_tick(
            "2026-06-18 05:00", datetime(2026, 6, 18, 5, tzinfo=zone), 124.0 - offset
        ),
    ]
    result = candle_grid_date_range(ticks, CandleInterval.FOUR_HOURS, 4.0, 144.0, 10.0)
    assert result == DateRange(
        start_time=datetime(2026, 6, 16, 5, tzinfo=zone),
        end_time=datetime(2026, 6, 18, 17, tzinfo=zone),
    )
    assert (
        candle_grid_date_range(ticks, CandleInterval.ONE_HOUR, 4.0, 144.0, 10.0) is None
    )
    assert (
        candle_grid_date_range(ticks[:1], CandleInterval.FOUR_HOURS, 4.0, 144.0, 10.0)
        is None
    )


def test_interval_candidates_prefer_visually_selected_text() -> None:
    np = pytest.importorskip("numpy")
    image = np.zeros((200, 500, 3), dtype=np.uint8)
    image[:] = (32, 32, 32)
    candidates = [
        _candidate("4h", 0.95, 100, 50, 130, 72),
        _candidate("1D", 0.60, 180, 50, 210, 72),
    ]
    image[48:75, 98:133] = (105, 105, 105)
    image[48:75, 178:213] = (235, 235, 235)

    intervals = interval_candidates(candidates, image_height=200, image=image)

    assert intervals[0].text == "1d"


def test_interval_candidates_split_combined_timeframe_ocr_text() -> None:
    np = pytest.importorskip("numpy")
    image = np.zeros((200, 500, 3), dtype=np.uint8)
    image[:] = (32, 32, 32)
    candidates = [
        _candidate("1h 4h", 0.60, 100, 50, 220, 72),
        _candidate("1D", 0.61, 260, 50, 300, 72),
    ]
    image[48:75, 98:150] = (245, 245, 245)
    image[48:75, 168:223] = (110, 110, 110)
    image[48:75, 258:303] = (125, 125, 125)

    intervals = interval_candidates(candidates, image_height=200, image=image)

    assert [candidate.text for candidate in intervals] == ["1h", "1d", "4h"]


def test_interval_candidates_ignore_price_label_outside_timeframe_bar() -> None:
    np = pytest.importorskip("numpy")
    image = np.full((1000, 600, 3), 32, dtype=np.uint8)
    candidates = [
        _candidate("1.15m", 0.95, 500, 170, 570, 200),
        _candidate("4h", 0.70, 180, 270, 220, 300),
    ]

    intervals = interval_candidates(candidates, image_height=1000, image=image)

    assert [candidate.text for candidate in intervals] == ["4h"]


@pytest.mark.parametrize(
    "text",
    [
        "9.15M",
        "11.3M",
        "1.14B",
        "302K",
        "Vol(SYN): 59.4M",
        "MA(10): 99.3M",
        "33.47%",
    ],
)
def test_volume_axis_labels_are_not_time_ticks(text: str) -> None:
    assert looks_like_time_tick(text) is False


def test_clipped_labels_cannot_anchor_a_timed_axis():
    candidates = [
        _candidate("6-03 09:00", 0.96, 0, 1710, 75, 1733),
        _candidate("2026-05-25 09:00", 0.97, 293, 1710, 543, 1733),
        _candidate("2026-06-1", 0.99, 662, 1710, 809, 1733),
    ]
    ticks = visible_time_ticks(candidates, 2340, "Asia/Seoul", image_width=810)
    assert [tick.raw_text for tick in ticks] == ["2026-05-25 09:00"]
    assert infer_visible_date_range(ticks, 810, CandleInterval.ONE_DAY) is None
    # A date-only axis still accepts a complete label at the frame edge.
    assert (
        len(visible_time_ticks(candidates[2:], 2340, "Asia/Seoul", image_width=810))
        == 1
    )


@pytest.mark.parametrize(
    ("fragment", "right", "y", "accept"),
    [
        ("-05-03 09:00", 175, 1710, True),
        ("-05-04 09:00", 175, 1710, False),
        ("-05-03 08:00", 175, 1710, False),
        ("-05-03", 175, 1710, False),
        ("09:00", 175, 1710, False),
        ("-05-03 09:00", 181, 1710, True),
        ("-05-03 09:00", 183, 1710, False),
        ("-05-03 09:00", 175, 1680, False),
    ],
)
def test_independent_clipped_date_and_clock_must_match_the_candle_grid(
    fragment, right, y, accept
):
    anchor = _candidate("2026-05-25 09:00", 0.99, 293, 1710, 543, 1733)
    clipped = _candidate(fragment, 0.93, 0, y, right, y + 23)
    ticks = visible_time_ticks([anchor, clipped], 2340, "Asia/Seoul", image_width=810)
    assert len(ticks) == 1
    first, last, pitch = 1, 801, 50 / 3
    observed = clipped_time_tick(
        [anchor, clipped], ticks[0], CandleInterval.ONE_DAY, first, last, pitch, 810
    )
    result = candle_grid_date_range(
        ticks, CandleInterval.ONE_DAY, first, last, pitch, observed
    )
    if accept:
        assert observed.raw_text == fragment
        assert result == DateRange(
            start_time=datetime(2026, 4, 30, tzinfo=ZoneInfo("UTC")),
            end_time=datetime(2026, 6, 18, tzinfo=ZoneInfo("UTC")),
        )
    else: assert result is None  # fmt: skip # noqa: E701


def test_time_axis_row_ignores_volume_legend_with_more_numeric_labels() -> None:
    candidates = [
        _candidate("Vol(SYN): 59.4M", 0.89, 43, 1496, 256, 1519),
        _candidate("Vol(USDT): 29.8M", 0.84, 274, 1496, 510, 1519),
        _candidate("MA(5): 93.4M", 0.85, 531, 1495, 711, 1521),
        _candidate("MA(10): 99.3M", 0.86, 731, 1496, 922, 1519),
        _candidate("2026-06-13 05:00", 0.89, 174, 1710, 412, 1733),
        _candidate("2026-06-24 17:00", 0.85, 536, 1710, 774, 1733),
    ]

    ticks = visible_time_ticks(candidates, 2340, "Asia/Seoul")

    assert [tick.raw_text for tick in ticks] == [
        "2026-06-13 05:00",
        "2026-06-24 17:00",
    ]


def test_time_axis_row_prefers_resolvable_dates_over_more_price_like_values() -> None:
    candidates = [
        _candidate("10.20", 0.95, 50, 1500, 100, 1520),
        _candidate("10.21", 0.95, 150, 1500, 200, 1520),
        _candidate("10.22", 0.95, 250, 1500, 300, 1520),
        _candidate("10.23", 0.95, 350, 1500, 400, 1520),
        _candidate("2026-06-13 05:00", 0.89, 174, 1710, 412, 1733),
        _candidate("2026-06-24 17:00", 0.85, 536, 1710, 774, 1733),
    ]

    ticks = visible_time_ticks(candidates, 2340, "Asia/Seoul")

    assert [tick.raw_text for tick in ticks] == [
        "2026-06-13 05:00",
        "2026-06-24 17:00",
    ]


def test_interval_can_be_inferred_from_date_range_and_candle_count() -> None:
    date_range = DateRange(
        start_time=datetime(2017, 8, 1, tzinfo=ZoneInfo("Asia/Seoul")),
        end_time=datetime(2027, 1, 1, tzinfo=ZoneInfo("Asia/Seoul")),
    )

    assert (
        infer_interval_from_date_range_and_candle_count(date_range, 93)
        == CandleInterval.ONE_WEEK
    )


def test_korean_stock_axis_dates_roll_over_year_and_ignore_annotation_dates() -> None:
    image_height = 1404
    candidates = [
        _candidate("28,900(-44.67%, 02/25)", 0.84, 300, 460, 520, 490),
        _candidate("5,663(182.36%, 08/22)", 0.88, 20, 980, 220, 1010),
        _candidate("25/08/07", 0.83, 0, 1168, 76, 1190),
        _candidate("10/01", 0.82, 80, 1168, 140, 1190),
        _candidate("12/01", 0.73, 160, 1168, 230, 1190),
        _candidate("02/02", 0.83, 250, 1168, 330, 1190),
        _candidate("04/01", 0.82, 340, 1168, 410, 1190),
        _candidate("06/01", 0.70, 430, 1168, 500, 1190),
        _candidate("08/06", 0.76, 540, 1168, 618, 1190),
    ]

    ticks = visible_time_ticks(candidates, image_height, "Asia/Seoul")

    assert [tick.raw_text for tick in ticks] == [
        "25/08/07",
        "10/01",
        "12/01",
        "02/02",
        "04/01",
        "06/01",
        "08/06",
    ]
    assert ticks[0].timestamp == datetime(2025, 8, 7, tzinfo=ZoneInfo("Asia/Seoul"))
    assert ticks[-1].timestamp == datetime(2026, 8, 6, tzinfo=ZoneInfo("Asia/Seoul"))


def test_selected_korean_mobile_daily_tab_is_recognized_from_highlight() -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    image = np.full((1404, 648, 3), 255, dtype=np.uint8)
    cv2.rectangle(image, (126, 359), (191, 420), (75, 180, 120), -1)

    candidate = selected_mobile_timeframe_candidate(cv2, np, image)

    assert candidate is not None
    assert candidate.text == "1d"


@pytest.mark.parametrize(
    ("title", "instrument", "form"),
    [
        ("XRPUSDT Spot", "spot_pair", ProductForm.CASH),
        ("XRPUSDT 현물", "spot_pair", ProductForm.CASH),
        ("XRPUSDT Perp", "perpetual_future", ProductForm.DERIVATIVE),
        ("XRPUSDT perpetual", "perpetual_future", ProductForm.DERIVATIVE),
        ("XRPUSDT", None, None),
        ("XRPUSDT Spot Perp", None, None),
    ],
)
def test_market_label_belongs_to_the_selected_crypto_title(title, instrument, form):
    candidates = [
        _candidate(title, 0.98, 20, 30, 220, 60),
        _candidate("Spot", 0.99, 20, 900, 80, 940),
        _candidate("ABCUSDT Perp", 0.86, 300, 100, 550, 130),
    ]
    header = symbol_candidates(candidates, 1200)[0]
    assert classify_instrument(candidates, header) == (
        "crypto" if form else None,
        instrument,
        form,
    )


@pytest.mark.parametrize(
    ("labels", "form"),
    [
        ([("Spot", 129, 51)], ProductForm.CASH),
        ([("Perp", 129, 51)], ProductForm.DERIVATIVE),
        ([("Spot", 129, 51), ("Perp", 171, 51)], None),
        ([("Price", 129, 51), ("Spot", 171, 51)], None),
        ([("Spot", 129, 120)], None),
        ([("Spot", 207, 51)], None),
    ],
)
def test_detached_market_badge_must_be_alone_next_to_the_ticker(labels, form):
    ticker = _candidate("BRUSDT", 0.99, 20, 40, 120, 80)
    candidates = [
        ticker,
        *[_candidate(word, 0.95, x, y, x + 35, y + 21) for word, x, y in labels],
    ]
    assert classify_instrument(candidates, ticker)[2] == form


@pytest.mark.parametrize(
    "label, expected",
    [
        ("BYBIT:ORCAUSDT", "BYBIT"),
        ("okx: JASMYUSDT", "OKX"),
        ("BINANCE：BTCUSDT", "BINANCE"),
        ("Index BTCUSDT / OKX:ETHUSDT", None),
        ("Chart source:BTCUSDT", None),
        ("BYBIT:BTCUSDT watchlist", None),
        ("BTCUSDT", None),
    ],
)
def test_only_a_venue_qualified_symbol_title_supplies_the_source_exchange(
    label, expected
):
    candidates = [
        _candidate(label, 0.95, 10, 8, 280, 45),
        _candidate("OKX", 0.99, 12, 570, 100, 610),
    ]
    assert (
        qualified_title_exchange(
            candidates, symbol_candidates(candidates, 720), (720, 900)
        )
        == expected
    )


@pytest.mark.parametrize(
    "score,left,top,extra",
    [
        (0.65, 8, 8, False),
        (0.98, 650, 8, False),
        (0.98, 10, 170, False),
        (0.98, 10, 8, True),
    ],
)
def test_weak_displaced_or_competing_venue_labels_do_not_bind_a_source_exchange(
    score, left, top, extra
):
    labels = [_candidate("BYBIT:BTCUSDT", score, left, top, left + 160, top + 30)]
    if extra: labels.append(_candidate("OKX:BTCUSDT", 0.99, 260, 10, 400, 47))  # fmt: skip # noqa: E701
    assert (
        qualified_title_exchange(labels, symbol_candidates(labels, 720), (720, 900))
        is None
    )


def test_korean_stock_screen_is_classified_as_cash_common_stock() -> None:
    candidates = [
        _candidate("온코닉테라퓨틱스", 0.92, 100, 30, 300, 60),
        _candidate("국내주식 주문", 0.88, 300, 1300, 450, 1330),
        _candidate("주식 현재가", 0.86, 150, 1300, 260, 1330),
    ]

    asset_class, instrument_type, product_form = classify_instrument(candidates)

    assert asset_class == "equity"
    assert instrument_type == "common_stock"
    assert product_form == ProductForm.CASH


def test_korean_stock_future_screen_is_classified_as_derivative() -> None:
    candidates = [
        _candidate("국내주식", 0.90, 100, 30, 200, 60),
        _candidate("주식선물", 0.90, 210, 30, 320, 60),
    ]

    asset_class, instrument_type, product_form = classify_instrument(candidates)

    assert asset_class == "equity"
    assert instrument_type == "stock_future"
    assert product_form == ProductForm.DERIVATIVE


def test_metadata_factory_selects_configured_backend() -> None:
    extractor = _metadata_extractor(
        Settings(metadata_extractor_backend="local_ocr", ocr_engine_pool_size=2)
    )
    hybrid_without_key = _metadata_extractor(
        Settings(metadata_extractor_backend="hybrid")
    )
    openai_configured_extractor = _metadata_extractor(
        Settings(metadata_extractor_backend="openai", openai_api_key="test-key")
    )
    heuristic_configured_extractor = _metadata_extractor(
        Settings(metadata_extractor_backend="heuristic")
    )

    assert isinstance(extractor, LocalChartMetadataExtractor)
    assert extractor.ocr_engine.pool_size == 2
    assert isinstance(hybrid_without_key, LocalChartMetadataExtractor)
    assert isinstance(openai_configured_extractor, OpenAIChartMetadataExtractor)
    assert isinstance(heuristic_configured_extractor, LocalChartMetadataExtractor)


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


def _parsed_tick(text: str, timestamp: datetime, center_x: float) -> ParsedTimeTick:
    return ParsedTimeTick(
        raw_text=text,
        timestamp=timestamp,
        confidence=0.9,
        center_x=center_x,
    )


def test_low_confidence_local_ocr_does_not_confirm_required_metadata(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        chart_metadata_ocr,
        "extract_local_chart_metadata",
        lambda **_kwargs: LocalMetadataExtraction(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            date_range=DateRange(
                start_time="2024-01-01T00:00:00+00:00",
                end_time="2024-01-03T00:00:00+00:00",
            ),
            confidence=0.34,
            symbol_candidates=(),
            interval_candidates=(),
            visible_time_ticks=(),
            candle_count_hint=48,
        ),
    )

    metadata = LocalChartMetadataExtractor(min_confidence=0.55).extract(
        AnalysisSearchRequest.model_validate({"request_id": "req-low-local-ocr"}),
        image_bytes=b"image",
    )

    assert metadata.missing_fields == ["symbol", "interval", "date_range"]
    assert metadata.candle_count_hint is None
    assert metadata.warnings[-1].code == "low_metadata_confidence"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ({"symbol": "BTCUSDT"}, ("spot_pair", ProductForm.CASH)),
        ({"symbol": "ETHUSDT"}, (None, None)),
        ({"instrumentType": "perpetual_future"}, ("perpetual_future", None)),
        ({"productForm": "derivative"}, (None, ProductForm.DERIVATIVE)),
    ],
)
def test_ocr_spot_title_respects_structured_source_fields(
    monkeypatch, source, expected
):
    local = LocalMetadataExtraction(
        symbol="BTCUSDT",
        interval=None,
        date_range=None,
        confidence=0.95,
        symbol_candidates=(_candidate("BTCUSDT", 0.99, 20, 30, 160, 60),),
        interval_candidates=(),
        visible_time_ticks=(),
        candle_count_hint=None,
        asset_class="crypto",
        instrument_type="spot_pair",
        product_form=ProductForm.CASH,
    )
    monkeypatch.setattr(
        chart_metadata_ocr, "extract_local_chart_metadata", lambda **_: local
    )
    request = AnalysisSearchRequest.model_validate(
        {"request_id": "source", "sourceChart": source}
    )
    metadata = LocalChartMetadataExtractor().extract(request, image_bytes=b"image")
    assert (metadata.instrument_type, metadata.product_form) == expected


@pytest.mark.parametrize(
    "source,expected",
    [
        ({"symbol": "BTCUSDT"}, "BYBIT"),
        ({"exchange": "TradingView"}, "BYBIT"),
        ({"exchange": "OKX"}, "OKX"),
        ({"symbol": "ETHUSDT"}, None),
        ({"assetClass": "equity"}, None),
    ],
)
def test_ocr_venue_requires_a_compatible_source(monkeypatch, source, expected):
    local = LocalMetadataExtraction(
        symbol="BTCUSDT",
        interval=None,
        date_range=None,
        exchange="BYBIT",
        confidence=0.98,
        symbol_candidates=(_candidate("BTCUSDT", 0.98, 10, 10, 160, 45),),
        interval_candidates=(),
        visible_time_ticks=(),
    )
    monkeypatch.setattr(
        chart_metadata_ocr, "extract_local_chart_metadata", lambda **_: local
    )
    request = AnalysisSearchRequest.model_validate(
        {"request_id": "venue-title", "sourceChart": source}
    )
    assert (
        LocalChartMetadataExtractor().extract(request, image_bytes=b"image").exchange
        == expected
    )


def test_inferred_interval_survives_local_metadata_adapter(monkeypatch) -> None:
    monkeypatch.setattr(
        chart_metadata_ocr,
        "extract_local_chart_metadata",
        lambda **_kwargs: LocalMetadataExtraction(
            symbol="BTCUSDT",
            interval=CandleInterval.ONE_HOUR,
            date_range=DateRange(
                start_time="2024-01-01T00:00:00+00:00",
                end_time="2024-01-03T00:00:00+00:00",
            ),
            confidence=0.72,
            symbol_candidates=(_candidate("BTCUSDT", 0.9, 40, 40, 140, 65),),
            interval_candidates=(),
            visible_time_ticks=(),
            candle_count_hint=48,
            interval_confidence=0.81,
        ),
    )

    metadata = LocalChartMetadataExtractor(min_confidence=0.55).extract(
        AnalysisSearchRequest.model_validate({"request_id": "req-inferred-interval"}),
        image_bytes=b"image",
    )

    assert metadata.interval == CandleInterval.ONE_HOUR
    assert "interval" not in metadata.missing_fields


def test_confident_fields_survive_low_aggregate_metadata_confidence(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        chart_metadata_ocr,
        "extract_local_chart_metadata",
        lambda **_kwargs: LocalMetadataExtraction(
            symbol="SYNUSDT",
            interval=CandleInterval.FOUR_HOURS,
            date_range=None,
            confidence=0.4446,
            symbol_candidates=(_candidate("SYNUSDT", 0.7963, 40, 40, 140, 65),),
            interval_candidates=(_candidate("4h", 0.6636, 180, 180, 220, 205),),
            visible_time_ticks=(),
            candle_count_hint=48,
        ),
    )

    metadata = LocalChartMetadataExtractor(min_confidence=0.55).extract(
        AnalysisSearchRequest.model_validate({"request_id": "req-partial-local-ocr"}),
        image_bytes=b"image",
    )

    assert metadata.symbol == "SYNUSDT"
    assert metadata.interval == CandleInterval.FOUR_HOURS
    assert metadata.date_range is None
    assert metadata.missing_fields == ["date_range"]
    assert metadata.candle_count_hint == 48
    assert metadata.confidence == pytest.approx(0.4446)
    assert metadata.warnings[-1].code == "low_metadata_confidence"


@pytest.mark.local_regression
def test_test6_adapter_keeps_confident_metadata_and_date_range(
    monkeypatch,
    local_chart_regression_results,
) -> None:
    local = local_chart_regression_results["test6.jpg"]
    monkeypatch.setattr(
        chart_metadata_ocr,
        "extract_local_chart_metadata",
        lambda **_kwargs: local,
    )

    metadata = LocalChartMetadataExtractor(min_confidence=0.55).extract(
        AnalysisSearchRequest.model_validate({"request_id": "req-test6-local-ocr"}),
        image_bytes=b"image",
    )

    assert local.confidence >= 0.55
    assert metadata.symbol == "SYNUSDT"
    assert metadata.interval == CandleInterval.FOUR_HOURS
    assert metadata.date_range == local.date_range
    assert metadata.date_range is not None
    # The first center is 55 four-hour slots before the June 13 05:00 KST tick.
    assert (
        metadata.date_range_inference_reason
        == "local OCR time ticks aligned to visible candle centers"
    )
    assert metadata.date_range.start_time == datetime(
        2026, 6, 3, 16, tzinfo=ZoneInfo("UTC")
    )
    assert metadata.date_range.end_time == datetime(
        2026, 6, 30, 0, tzinfo=ZoneInfo("UTC")
    )
    assert metadata.visible_time_ticks == (
        "2026-06-13 05:00",
        "2026-06-24 17:00",
    )
    assert metadata.missing_fields == []


@pytest.mark.local_regression
def test_local_ocr_structures_postprocessing_runtime_failure(
    monkeypatch,
    caplog,
) -> None:
    def fail_processing(*_args, **_kwargs):
        raise ValueError("private OCR details")

    monkeypatch.setattr(
        chart_ocr_debug,
        "write_debug_images",
        fail_processing,
    )

    image_path = Path("testImg") / "test6.jpg"
    if not image_path.exists():
        pytest.skip("test6 regression image is not available")
    result = chart_metadata_ocr.extract_local_chart_metadata(image_path.read_bytes())

    assert result.confidence == 0.0
    assert result.warnings[0].code == "metadata_extraction_failed"
    assert result.warnings[0].message == "local OCR metadata extraction failed"
    record = next(
        item
        for item in caplog.records
        if getattr(item, "failure_stage", None) == "local_ocr_metadata_processing"
    )
    assert record.error_type == "ValueError"
    assert "private OCR details" not in result.warnings[0].message
