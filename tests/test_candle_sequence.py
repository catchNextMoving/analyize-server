from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.candle_features.encoding import (
    build_feature_point_window_feature,
    resample_series,
)
from app.candle_features.models import CandleFeaturePoint
from app.chart_interpretation.image.candle_sequence import (
    CandleSequence,
    PixelCandle,
    _read_compressed_dojis,
    _supports_reversed_palette,
    attached_stem_bounds,
    detect_candle_sequence,
    reversed_panel_extension,
    time_axis_candle_centers,
)
from app.chart_interpretation.image.chart_image_validation import (
    ChartImageKind,
    LocalChartImageValidator,
)
from app.chart_interpretation.image.chart_region import (
    ChartRegion,
    ChartRegionDetection,
    detect_chart_region,
)
from app.chart_interpretation.image.preprocessing import ImageCandlePreprocessing
from app.chart_interpretation.image.regular_candles import (
    _consensus_bodies,
    _dense_centers,
    _hollow_readings,
    _matches_neighbor_prices,
    _read_beside_detached_guide,
    _read_inside_clipped_edge,
    detect_regular_candles,
)
from app.chart_interpretation.metadata.models import (
    ALIGNED_CANDLE_DATE_RANGE_REASON,
    ExtractedChartMetadata,
)
from app.chart_interpretation.shape.chart_shape import (
    ImageShapeExtractor,
    _confirms_conflicting_pixel_count,
    _observed_prices,
)
from app.chart_interpretation.shape.shape_normalization import (
    normalize_feature_price_levels,
)
from app.chart_interpretation.shape.shape_sampling import extract_sequence_points
from app.contracts.search import DateRange
from app.query_preparation.projection import project_feature_input_pattern
from app.shared.enums import CandleInterval

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


@pytest.mark.parametrize("guide_y", [None, 21, 337])
@pytest.mark.parametrize("offset", [0, 330, 650])
@pytest.mark.parametrize("independent_ranges", [False, True])
def test_padded_chart_requires_continuous_prices_and_retains_pixel_coordinates(
    offset, independent_ranges, guide_y
):
    image = np.full((380, 900, 3), 242, dtype=np.uint8)
    previous = 175
    expected = []
    for i, delta in enumerate([11, 7, -16, -4, 22, -7, 13, 6, -9, 14, -8, -11]):
        opening = (95 if i % 2 else 245) if independent_ranges else previous
        close = previous + delta
        top, bottom = sorted((opening, close))
        color = (94, 145, 13) if close < opening else (67, 52, 215)
        x = offset + 17 + i * 14
        cv2.line(image, (x, top - 6), (x, bottom + 8), color, 1)
        cv2.rectangle(image, (x - 4, top), (x + 4, bottom), color, -1)
        expected.append((x, opening, top - 6, bottom + 8, close))
        previous = close
    if guide_y is not None: cv2.line(image, (0, guide_y), (899, guide_y + 7), (150, 52, 172), 2)  # fmt: skip # noqa: E701
    sequence = detect_regular_candles(cv2, np, image)
    if independent_ranges:
        assert sequence is None
    else:
        assert sequence is not None and sequence.x_start == expected[0][0]
        assert [
            (c.x, c.open, c.high, c.low, c.close) for c in sequence.candles
        ] == expected


@pytest.mark.parametrize(
    "extra_ink",
    [
        "ringing",
        "corner_shift",
        "two_backgrounds",
        "second_line",
        "annotation",
        "distant_mark",
    ],
)
def test_detached_guide_preserves_prices_only_with_a_consistent_core(extra_ink):
    image = np.full((310, 800, 3), 35, dtype=np.uint8)
    opening = 135
    for i, delta in enumerate([15, 8, -18, -5, 24, -6] * 3):
        x = 215 + i * 14
        close = opening + delta
        top, bottom = sorted((opening, close))
        color = (94, 145, 13) if close < opening else (67, 52, 215)
        cv2.line(image, (x, top - 6), (x, bottom + 8), color, 1)
        cv2.rectangle(image, (x - 4, top), (x + 4, bottom), color, -1)
        opening = close
    expected = detect_regular_candles(cv2, np, image)
    assert expected is not None
    image[21:23] = (145, 88, 135)
    image[17, ::16] = (53, 47, 49)
    if extra_ink == "second_line": image[15] = (54, 48, 37)  # fmt: skip # noqa: E701
    if extra_ink == "annotation": image[23:26, 388:390] = (150, 97, 144)  # fmt: skip # noqa: E701
    if extra_ink == "distant_mark": image[10, 413] = (55, 47, 49)  # fmt: skip # noqa: E701
    if extra_ink in ("corner_shift", "two_backgrounds"): image[0, -1] = (43, 35, 39)  # fmt: skip # noqa: E701
    if extra_ink == "two_backgrounds": image[-8:] = (49, 28, 42)  # fmt: skip # noqa: E701
    recovered = _read_beside_detached_guide(cv2, np, image)
    if extra_ink in ("ringing", "corner_shift"): assert recovered == expected  # fmt: skip # noqa: E701
    else: assert recovered is None  # fmt: skip # noqa: E701


@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("jpeg", [False, True])
def test_padded_panel_recovers_complete_bodies_beside_an_offscreen_center(side, jpeg):
    width, count, pitch = 900, 18, 14
    image = np.full((320, width, 3), 35, dtype=np.uint8)
    first = -1 if side == "left" else width - (count - 1) * pitch
    opening = 160
    expected = []
    for index, delta in enumerate([11, 7, -16, -4, 22, -7] * 3):
        x = first + index * pitch
        close = opening + delta
        high, low = min(opening, close) - 6, max(opening, close) + 8
        color = (94, 145, 13) if close < opening else (67, 52, 215)
        cv2.line(image, (x, high), (x, low), color, 2)
        cv2.rectangle(
            image, (x - 4, min(opening, close)), (x + 4, max(opening, close)), color, -1
        )
        if 0 <= x < width: expected.append((x, opening, high, low, close))  # fmt: skip # noqa: E701
        opening = close
    if jpeg:
        ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 85])
        assert ok
        image = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    seq = detect_regular_candles(cv2, np, image)
    assert seq and seq.count == len(expected)
    actual = [(c.x, c.open, c.high, c.low, c.close) for c in seq.candles]
    assert np.max(np.abs(np.array(actual) - expected)) <= 3


def test_an_edge_artifact_cannot_replace_a_slot_with_an_onscreen_center():
    image = np.full((232, 520, 3), 240, dtype=np.uint8)
    for i in range(18):
        x = 256 + 14 * i
        opening, close = 60 + i * 4, 66 + i * 4
        cv2.line(image, (x, opening - 8), (x, close + 9), (33, 35, 200), 1)
        cv2.rectangle(image, (x - 4, opening), (x + 4, close), (33, 35, 200), -1)
    image[150:165, -2:] = (33, 35, 200)
    assert (
        _read_inside_clipped_edge(cv2, np, image, image[0, -1].astype(int), 238, 520)
        is None
    )


@pytest.mark.parametrize("red_up", [False, True])
def test_lattice_reads_both_palette_conventions_from_the_same_price_path(red_up):
    image = np.full((240, 370, 3), 32, dtype=np.uint8)
    opening = 102
    expected = []
    for i, delta in enumerate([9, 7, -5, -11, -4, 4] * 5):
        close = opening + delta
        x = 12 + 11 * i
        green = (close < opening) != red_up
        color = (124, 174, 37) if green else (66, 60, 223)
        top, bottom = sorted((opening, close))
        cv2.line(image, (x, top - 5), (x, bottom + 4), color, 1)
        cv2.rectangle(image, (x - 3, top), (x + 3, bottom), color, -1)
        expected.append((opening, close))
        opening = close
    seq = detect_candle_sequence(cv2, np, image, (12, 331))
    assert seq is not None
    assert [(c.open, c.close) for c in seq.candles] == expected


@pytest.mark.parametrize("control", ["gap", "isolated_run", "single_color", "doji"])
def test_palette_inference_requires_evidence_across_every_visible_run(control):
    candles = []
    opening = 110
    for i, delta in enumerate([7, 11, -9, -6] * 6):
        close = opening + delta
        top, bottom = sorted((opening, close))
        candles.append(
            PixelCandle(i * 10, top, bottom, top - 3, bottom + 4, close > opening)
        )
        opening = close
    assert _supports_reversed_palette(candles)
    if control == "gap":
        c = candles[12]
        candles[12] = PixelCandle(
            c.x, c.body_top + 24, c.body_bottom + 24, c.high + 24, c.low + 24, c.bullish
        )
    elif control == "isolated_run": candles[1] = None  # fmt: skip # noqa: E701
    elif control == "single_color": candles = [PixelCandle(c.x, c.body_top, c.body_bottom, c.high, c.low, True) for c in candles]  # fmt: skip # noqa: E701
    else: candles = [PixelCandle(c.x, c.body_top, c.body_top, c.high, c.low, c.bullish) for c in candles]  # fmt: skip # noqa: E701
    assert not _supports_reversed_palette(candles)


@pytest.mark.parametrize(
    "gaps,expected",
    [((8,), (7, 8)), ((40,), (39, 40)), ((20,), None), ((8, 40), None), ((1,), None)],
)
def test_reversed_panel_extension_preserves_slots_and_requires_one_external_jump(
    gaps, expected
):
    opening = 110
    candles = []
    for i, delta in enumerate([7, 11, 9, -6, -9, -7] * 8):
        if i in gaps: opening += 27  # fmt: skip # noqa: E701
        closing = opening + delta
        top, bottom = sorted((opening, closing))
        candles.append(
            PixelCandle(i * 10, top, bottom, top - 4, bottom + 4, closing > opening)
        )
        opening = closing
    sequence = CandleSequence(tuple(candles), 10.0, 0.0)
    result = reversed_panel_extension(sequence, 120, 360)
    if expected is None:
        assert result is None
        return
    assert result is not None and result.count == sequence.count
    assert tuple(i for i, c in enumerate(result.candles) if c is None) == expected
    for i, c in enumerate(result.candles):
        if c: assert (c.x, c.open, c.close) == (candles[i].x, candles[i].close, candles[i].open)  # fmt: skip # noqa: E701


@pytest.mark.parametrize(
    "evidence", ["agree", "one_level", "nearby_levels", "conflicting_wicks"]
)
def test_hollow_candle_consensus_needs_separate_agreeing_measurements_per_slot(
    evidence,
):
    samples = []
    for i in range(24):
        candle = PixelCandle(10 + 8 * i, 20, 24, 17, 28, bool(i % 2))
        samples.append((30, candle, 5))
        if i != 12 or evidence != "one_level":
            cut = 32 if i == 12 and evidence == "nearby_levels" else 40
            samples.append((cut, candle, 5))
        if i == 12 and evidence == "conflicting_wicks":
            other = PixelCandle(candle.x, 20, 24, 10, 28, candle.bullish)
            samples.extend([(45, other, 5), (52, other, 5)])
    checks = []
    result = _consensus_bodies(np, samples, checks)
    assert not checks
    if evidence == "agree": assert [c.x for c, w in result] == [10 + 8 * i for i in range(24)]  # fmt: skip # noqa: E701
    else: assert not result  # fmt: skip # noqa: E701


def test_hollow_center_requires_monotone_contrast_stable_geometry_and_neighbor_prices():
    filled = PixelCandle(12, 20, 25, 18, 27, False)
    hollow = PixelCandle(12, 20, 25, 18, 27, True)
    low = [(2, c, filled, 5) for c in (23, 30)]
    high = [(3, c, hollow, 5) for c in (36, 42, 51)]
    assert _hollow_readings(low + high) == high
    assert not _hollow_readings(low + high[:2])
    assert not _hollow_readings(low + high + [(2, 45, filled, 5)])
    assert not _hollow_readings(
        low + high + [(3, 55, PixelCandle(12, 20, 25, 12, 27, True), 5)]
    )
    left = PixelCandle(4, 21, 25, 18, 27, False)
    right = PixelCandle(20, 20, 26, 19, 31, False)
    candles = [left, hollow, right]
    assert _matches_neighbor_prices(candles, 1)
    assert not _matches_neighbor_prices([left, filled, right], 1)
    assert not _matches_neighbor_prices(candles, 0)
    assert not _matches_neighbor_prices(candles, 2)


@pytest.mark.parametrize("tail_contrast", [None, 32, 125])
def test_low_contrast_jpeg_preserves_the_observed_candle_grid(tail_contrast):
    from PIL import Image, ImageDraw

    width, height, count = 710, 340, 96
    rng = np.random.default_rng(0)
    centers = np.rint(np.linspace(12, width - 23, count)).astype(int)
    prices = np.r_[0, rng.integers(-12, 13, count).cumsum()]
    prices = np.rint(52 + (prices - prices.min()) / (1 + np.ptp(prices)) * 233).astype(
        int
    )
    canvas = Image.new("L", (2 * width, 2 * height), 26)
    draw = ImageDraw.Draw(canvas)
    for y in range(20, 320, 56): draw.line((24, 2*y, 2*(width-20), 2*y), fill=51, width=2)  # fmt: skip # noqa: E701
    for i, center in enumerate(centers):
        x = 2 * int(center)
        opening, closing = map(int, prices[i : i + 2])
        top, bottom = sorted((opening, closing))
        high = top - int(rng.integers(2, 11))
        low = bottom + int(rng.integers(2, 11))
        draw.line((x, 2 * high, x, 2 * low), fill=151, width=2)
        draw.rectangle(
            (x - 4, 2 * top, x + 4, 2 * bottom),
            outline=151,
            fill=26 if closing < opening else 151,
            width=2,
        )
    if tail_contrast is not None:
        x = 2 * (width - 6)
        draw.line((x, 140, x, 188), fill=26 + tail_contrast, width=2)
        draw.rectangle((x - 4, 154, x + 4, 174), fill=26 + tail_contrast)
    raster = np.array(canvas.resize((width, height), Image.Resampling.LANCZOS))
    ok, jpeg = cv2.imencode(".jpg", raster, [cv2.IMWRITE_JPEG_QUALITY, 81])
    assert ok
    sequence = detect_regular_candles(cv2, np, cv2.imdecode(jpeg, cv2.IMREAD_COLOR))
    if tail_contrast is not None:
        assert sequence is None
        return
    assert sequence is not None and sequence.count == count
    assert (
        max(abs(c.x - x) for c, x in zip(sequence.candles, centers, strict=True)) <= 0.5
    )
    np.testing.assert_array_less(
        np.quantile(np.abs([c.close for c in sequence.candles] - prices[1:]), 0.90), 3
    )


@pytest.mark.parametrize("wall", ["left", "right", "missing", "center"])
def test_monochrome_caps_need_a_side_wall_to_measure_the_hollow_body(wall):
    image = np.full((165, 346, 3), 242, dtype=np.uint8)
    image[16::27] = 209
    opening = 83
    expected = []
    for i, delta in enumerate([12, 8, -9, -11] * 9):
        close = opening + delta
        x = 14 + 9 * i
        top, bottom = sorted((opening, close))
        cv2.line(image, (x, top - 5), (x, bottom + 6), (46, 46, 46), 1)
        cv2.rectangle(image, (x - 2, top), (x + 2, bottom), (46, 46, 46), -1)
        if close < opening:
            image[top + 1 : bottom, x - 2 : x + 3] = 242
            column = {"left": x - 2, "right": x + 2, "center": x}.get(wall)
            if column is not None: image[top+1:bottom, column] = 46  # fmt: skip # noqa: E701
        expected.append((opening, close))
        opening = close
    sequence = detect_regular_candles(cv2, np, image)
    if wall in ("missing", "center"):
        assert sequence is None
        return
    assert sequence is not None
    assert [(c.open, c.close) for c in sequence.candles] == expected


@pytest.mark.parametrize("stem,found", [(True, True), (False, False)])
def test_recover_compressed_doji_only_when_the_center_stem_crosses_the_body(
    stem, found
):
    image = np.full((84, 210, 3), 28, dtype=np.uint8)
    pitch, first = 9, 12
    candles = [PixelCandle(first + i * pitch, 35, 38, 26, 47, True) for i in range(20)]
    x = first + 10 * pitch
    color = (35, 160, 70)
    if stem: cv2.line(image, (x, 27), (x, 47), color, 1)  # fmt: skip # noqa: E701
    cv2.line(image, (x - 2, 36), (x + 2, 36), color, 1)
    candles[10] = None
    hue = int(cv2.cvtColor(image, cv2.COLOR_BGR2HSV)[36, x, 0])
    assert (
        _read_compressed_dojis(cv2, np, image, candles, {hue: 5}, pitch, first) == first
    )
    candle = candles[10]
    assert (candle is not None) is found
    if found: assert (candle.open, candle.high, candle.low, candle.close) == (36, 27, 47, 36)  # fmt: skip # noqa: E701


@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize(
    "mark", ["candle", "wide_label", "no_wicks", "price_gap", "interior"]
)
def test_only_connected_candle_geometry_extends_the_sequence_into_the_header(
    side, mark
):
    image = np.full((240, 360, 3), 28, dtype=np.uint8)
    centers = [20 + 12 * i for i in range(24)]
    green, red = (120, 176, 35), (72, 58, 224)
    edge = 0 if side == "left" else len(centers) - 1
    target = len(centers) // 2 if mark == "interior" else edge
    for i, x in enumerate(centers):
        o, c = (32, 48) if i % 2 == 0 else (48, 32)
        if i == target - 1: o, c = 48, 32  # fmt: skip # noqa: E701
        if i == target + 1: o, c = 32, 48  # fmt: skip # noqa: E701
        if i == target:
            o, c = (8, 32) if side == "left" else (32, 8)
            if mark == "price_gap": o, c = (8, 18) if side == "left" else (18, 8)  # fmt: skip # noqa: E701
        top, bottom = sorted((o, c))
        color = green if c < o else red
        if i != target or mark != "no_wicks": cv2.line(image, (x, top - 4), (x, bottom + 5), color, 1)  # fmt: skip # noqa: E701
        half = 8 if i == target and mark == "wide_label" else 3
        cv2.rectangle(image, (x - half, top), (x + half, bottom), color, -1)
    sequence = detect_candle_sequence(cv2, np, image, (centers[0], centers[-1]))
    assert sequence is not None
    candle = next(
        (c for c in sequence.candles if c and abs(c.x - centers[target]) < 1), None
    )
    if mark != "candle":
        assert candle is None
        return
    assert (candle.high, candle.low) == (4, 37)
    assert (candle.open, candle.close) == ((8, 32) if side == "left" else (32, 8))
    assert sequence.recovered_from_gaps


@pytest.mark.parametrize("side", ["left", "right"])
@pytest.mark.parametrize("break_chain", [False, True])
def test_adjacent_upper_bodies_stop_at_the_first_unconfirmed_slot(side, break_chain):
    image = np.full((260, 350, 3), 28, dtype=np.uint8)
    centers = [20 + 12 * i for i in range(24)]
    # End the ordinary run at 32, then enter the header in three movements.
    prices = [(32, 48), (48, 32)] * 10 + [(32, 32), (32, 12), (12, 6), (6, 14)]
    if side == "left": prices = [(c, o) for o, c in reversed(prices)]  # fmt: skip # noqa: E701
    for i, (x, (opening, close)) in enumerate(zip(centers, prices, strict=True)):
        if break_chain and i == (1 if side == "left" else 22): continue  # fmt: skip # noqa: E701
        top, bottom = sorted((opening, close))
        color = (120, 176, 35) if close <= opening else (72, 58, 224)
        cv2.line(image, (x, top - 3), (x, bottom + 5), color, 1)
        cv2.rectangle(image, (x - 3, top), (x + 3, bottom), color, -1)
    sequence = detect_candle_sequence(cv2, np, image, (centers[0], centers[-1]))
    assert sequence is not None
    observed = {round(c.x) for c in sequence.candles if c}
    outer = centers[:3] if side == "left" else centers[-3:][::-1]
    assert [x in observed for x in outer] == [not break_chain, not break_chain, True]


@pytest.mark.parametrize("include_volume", [False, True])
def test_two_missing_price_bodies_stay_empty_above_a_cropped_histogram(include_volume):
    image = np.full((252, 380, 3), 30, dtype=np.uint8)
    xs = [18 + 12 * i for i in range(28)]
    missing = {12, 13}
    for i, x in enumerate(xs):
        top = 74 + (i % 5) * 4
        color = (120, 176, 35) if i % 2 else (72, 58, 224)
        if i not in missing:
            cv2.line(image, (x, top - 5), (x, top + 20), color, 1)
            cv2.rectangle(image, (x - 3, top), (x + 3, top + 14), color, -1)
        if include_volume:
            cv2.rectangle(image, (x - 3, 228 + (i % 6) * 3), (x + 3, 251), color, -1)
    sequence = detect_candle_sequence(cv2, np, image, (xs[0], xs[-1]))
    assert sequence is not None
    observed = {round(c.x): c for c in sequence.candles if c}
    assert set(observed) == {x for i, x in enumerate(xs) if i not in missing}
    assert all(c.low < 120 for c in observed.values())


def test_real_clipped_price_bodies_survive_colored_marks_above_the_chart():
    image = np.full((252, 380, 3), 30, dtype=np.uint8)
    xs = [18 + 12 * i for i in range(28)]
    for i, x in enumerate(xs):
        color = (120, 176, 35) if i % 2 else (72, 58, 224)
        top = 186 + (i % 7) * 5
        cv2.rectangle(image, (x - 3, top), (x + 3, 251), color, -1)
        if i % 2 == 0: cv2.rectangle(image, (x - 3, 55), (x + 3, 60), color, -1)  # fmt: skip # noqa: E701
    sequence = detect_candle_sequence(cv2, np, image, (xs[0], xs[-1]))
    assert sequence is not None
    assert all(c and c.low == 251 for c in sequence.candles)


def test_unobserved_candle_keeps_its_time_slot_without_supplying_a_price():
    candles = [
        PixelCandle(i * 8, 20 + i, 25 + i, 10 + i, 35 + i, True) for i in range(24)
    ]
    candles[7] = None
    prices, mask = _observed_prices([None, *candles])
    assert len(mask) == 24 and not mask[7] and sum(mask) == 23
    assert all(len(column) == 23 for column in prices)
    assert prices[1][0] == 1 and prices[2][-1] == 0
    assert _observed_prices([None] * 4 + candles) == ((), ())
    assert _observed_prices(candles[:6] + [None] * 4 + candles[10:]) == ((), ())


def test_image_price_normalization_preserves_linear_relative_height():
    points = [CandleFeaturePoint(p, 0.5, 0.25, 0.25) for p in (10, 11, 12, 14)]
    assert [p.price_level for p in normalize_feature_price_levels(points)] == [
        0,
        0.25,
        0.5,
        1,
    ]


def test_dense_wicks_recover_subpixel_pitch_when_a_terminal_body_is_thin():
    centers = np.rint(30 + (np.arange(97) + 0.5) * 312 / 97).astype(int)
    stems = np.zeros(390, dtype=bool)
    stems[centers] = True
    stems[centers[50]] = False
    recovered = _dense_centers(np, stems, np.array([31, 340]))
    np.testing.assert_array_equal(recovered, centers)


def _chart(*, overlays=False):
    image = np.full((700, 850, 3), (40, 32, 26), dtype=np.uint8)
    closes = []
    for index in range(48):
        x = 22 + index * 14
        close = 610 - index * 3 - (300 if index >= 39 else 0)
        opening = close + (20 if index % 3 else -15)
        high, low = min(opening, close) - 7, max(opening, close) + 9
        if index == 26:
            high -= 80
        color = (150, 185, 35) if opening > close else (80, 55, 230)
        cv2.line(image, (x, high), (x, low), color, 2)
        cv2.rectangle(
            image, (x - 5, min(opening, close)), (x + 5, max(opening, close)), color, -1
        )
        closes.append(close)
    if overlays:
        cv2.rectangle(image, (180, 85), (280, 115), (80, 55, 230), 1)
        cv2.putText(
            image,
            "-175.52",
            (185, 108),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.5,
            (80, 55, 230),
            1,
        )
        for x in range(0, 850, 12):
            cv2.line(image, (x, 110), (x + 7, 110), (80, 55, 230), 2)
        cv2.line(image, (10, 640), (680, 280), (180, 60, 180), 2)
    return image, closes


@pytest.mark.parametrize("kind", ["missing", "short", "ambiguous"])
def test_short_body_needs_a_unique_visible_rectangle(kind):
    image, _ = _chart()
    x = 22 + 21 * 14
    image[:, x - 6 : x + 7] = (40, 32, 26)
    if kind != "missing": cv2.rectangle(image, (x-5, 546), (x+5, 549), (150, 185, 35), -1)  # fmt: skip # noqa: E701
    if kind == "ambiguous": cv2.rectangle(image, (x-5, 567), (x+5, 570), (150, 185, 35), -1)  # fmt: skip # noqa: E701
    series = detect_candle_sequence(cv2, np, image, (22, 680))
    candle = series.candles[21]
    if kind == "short": assert (candle.body_top, candle.body_bottom) == (546, 549)  # fmt: skip # noqa: E701
    else:
        assert candle is None


@pytest.mark.parametrize("wick", [False, True])
def test_terminal_short_body_needs_a_narrow_attached_wick(wick):
    image, closes = _chart()
    x, y = 22 + 48 * 14, closes[-1]
    if wick: cv2.line(image, (x, y-8), (x, y+9), (150, 185, 35), 1)  # fmt: skip # noqa: E701
    cv2.rectangle(image, (x - 5, y), (x + 5, y + 3), (150, 185, 35), -1)
    series = detect_candle_sequence(cv2, np, image, (22, 680))
    assert series.count == (49 if wick else 48)
    if wick: assert series.candles[-1].high == y-8  # fmt: skip # noqa: E701


@pytest.mark.parametrize(
    "inferred,badge,reason,target,measured",
    [
        (True, None, "local OCR x-axis tick interpolation", None, True),
        (False, None, None, None, False),
        (True, 400, None, None, False),
        (True, None, ALIGNED_CANDLE_DATE_RANGE_REASON, None, False),
        (True, None, None, 24, False),
    ],
)
def test_inferred_calendar_conflict_requires_independent_image_geometry(
    inferred, badge, reason, target, measured
):
    image, _ = _chart()
    payload = cv2.imencode(".png", image)[1].tobytes()
    metadata = ExtractedChartMetadata(
        None,
        CandleInterval.ONE_DAY,
        DateRange(
            start_time=datetime(2020, 1, 1, tzinfo=timezone.utc),
            end_time=datetime(2022, 1, 1, tzinfo=timezone.utc),
        ),
        [],
        date_range_is_inferred=inferred,
        visible_time_ticks=("2020", "2022"),
        candle_count_hint=badge,
        date_range_inference_reason=reason,
    )
    shape = ImageShapeExtractor().extract_shape_points(metadata, payload, target)
    assert bool(shape.image_price_channels) is measured
    assert (
        any(w.code.value == "low_metadata_confidence" for w in shape.warnings)
        is measured
    )
    if measured: assert shape.quality.candle_count_estimate == 48  # fmt: skip # noqa: E701
    if target: assert len(shape.points) == target  # fmt: skip # noqa: E701


@pytest.mark.local_regression
@pytest.mark.parametrize(
    "name,bottom,count", [("qnt_1h.jpg", 1458, 129), ("nmr_1h.jpg", 1375, 48)]
)
def test_price_crop_keeps_measured_mobile_chart_extent(name, bottom, count):
    path = Path("testImg") / name
    if not path.exists(): pytest.skip(f"local chart fixture unavailable: {path}")  # fmt: skip # noqa: E701
    image = cv2.imread(str(path))
    panel = ImageCandlePreprocessing(cv2, np, image[702:bottom, :972])
    assert panel.region_detection().method == "observed_candle_panel"
    assert abs(panel.candle_sequence().count - count) <= 2


@pytest.mark.parametrize(
    "missing,temporal,expected",
    [(False, 96, False), (True, 145, False), (False, 145, True)],
)
def test_measured_count_requires_every_slot_and_a_large_calendar_conflict(
    missing, temporal, expected
):
    from types import SimpleNamespace

    candles = [
        PixelCandle(i * 12, 50 + i, 55 + i, 48 + i, 57 + i, True) for i in range(48)
    ]
    if missing: candles[20] = None  # fmt: skip # noqa: E701
    sequence = CandleSequence(tuple(candles), 12, 0)
    detector = SimpleNamespace(
        candle_sequence=lambda: sequence,
        region_detection=lambda: ChartRegionDetection(
            ChartRegion(0, 120, 0, 640), 0.85, "colored_content"
        ),
    )
    assert _confirms_conflicting_pixel_count(detector, 48, temporal) is expected


def test_compressed_stepped_histogram_is_not_a_whole_price_panel():
    image = np.full((300, 600, 3), 30, dtype=np.uint8)
    rng = np.random.default_rng(34019)
    for x in range(12, 591, 12):
        baseline = 280 - 30 * (x // 120)
        y = int(rng.integers(20, baseline))
        color = (142, 189, 45) if x % 24 else (75, 66, 235)
        cv2.rectangle(image, (x - 3, y), (x + 3, baseline), color, -1)
    encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 45])[1]
    decoded = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    assert detect_chart_region(cv2, np, decoded, 48).method != "observed_candle_panel"


def test_solid_price_wicks_stop_inside_overlapping_pale_volume():
    image, _ = _chart()
    price, volume = (80, 55, 230), (175, 169, 244)
    for i in (21, 24):
        x = 22 + i * 14
        image[:, x - 6 : x + 7] = (40, 32, 26)
        cv2.rectangle(image, (x - 5, 540), (x + 5, 684), volume, -1)
        cv2.line(image, (x + 1, 505), (x + 1, 571), price, 1)
        cv2.rectangle(image, (x - 5, 520), (x + 5, 550), price, -1)
    series = detect_candle_sequence(cv2, np, image, (22, 680))
    for i in (21, 24):
        candle = series.candles[i]
        assert (candle.high, candle.low) == (505, 571)


def test_image_embedding_keeps_a_native_peak_between_two_samples():
    image, closes = _chart()
    image = image[:, :677].copy()
    x = 22 + 23 * 14
    image[:, x - 6 : x + 7] = (40, 32, 26)
    cv2.line(image, (x, 51), (x, 95), (150, 185, 35), 2)
    cv2.rectangle(image, (x - 5, 61), (x + 5, 84), (150, 185, 35), -1)
    closes = closes[:47]
    closes[23] = 61
    _, encoded = cv2.imencode(".png", image)
    extracted = ImageShapeExtractor().extract_shape_points(
        ExtractedChartMetadata(None, None, None, []), encoded.tobytes(), None
    )
    assert len(extracted.points) == 48
    assert extracted.native_close_levels == tuple(-v for v in closes)
    opening, high, low, closing = extracted.image_price_channels
    assert len(closing) == len(closes) and max(high) == 1 and min(low) == 0
    assert all(
        lo <= min(o, c) <= max(o, c) <= hi
        for o, hi, lo, c in zip(opening, high, low, closing, strict=True)
    )
    assert opening[0] > closing[0] and opening[1] < closing[1]
    assert high[26] - max(opening[26], closing[26]) > high[25] - max(
        opening[25], closing[25]
    )
    feature = build_feature_point_window_feature(
        extracted.points, 48, native_close_levels=extracted.native_close_levels
    )
    levels = np.asarray(closes, dtype=float)
    expected = resample_series(((levels.max() - levels) / np.ptp(levels)).tolist(), 48)
    assert max(expected) < 1
    assert feature.vector[::4] == pytest.approx(expected)


def test_compressed_price_panel_can_fit_centers_without_a_color_extent():
    image, _ = _chart(overlays=True)
    image = cv2.resize(image, None, fx=0.7, fy=0.7, interpolation=cv2.INTER_AREA)
    _, raw = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 65])
    image = cv2.imdecode(raw, cv2.IMREAD_COLOR)
    sequence = detect_candle_sequence(cv2, np, image, None)
    assert sequence is not None
    assert time_axis_candle_centers(cv2, np, image, sequence, 0) == pytest.approx(
        (22 * 0.7, 680 * 0.7), abs=1
    )


@pytest.mark.parametrize("wick", [True, False])
def test_faint_edges_of_a_narrow_terminal_body_require_an_attached_wick(wick):
    hsv = np.zeros((48, 66, 3), np.uint8)
    candles = tuple(PixelCandle(6.0 * i, 20, 25, 18, 28, True) for i in range(1, 9))
    for c in candles: hsv[20:26, int(c.x)-1:int(c.x)+2] = (80, 190, 180)  # fmt: skip # noqa: E701
    hsv[23:25, 53:56] = (80, 50, 180)
    hsv[23:25, 54] = (80, 110, 180)
    if wick: hsv[19:23, 54] = (80, 80, 165)  # fmt: skip # noqa: E701
    image = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
    assert time_axis_candle_centers(
        cv2, np, image, CandleSequence(candles, 6, 6), 0
    ) == (6, 54 if wick else 48)


def test_time_axis_extends_over_bodies_and_stops_at_a_gap():
    image, _ = _chart()
    # The panel boundary excludes two bodies at either edge. An overlay and a
    # detached, body-colored rectangle sit beyond the last genuine candle.
    cv2.line(image, (681, 300), (830, 300), (150, 185, 35), 3)
    cv2.rectangle(image, (717, 250), (727, 284), (150, 185, 35), -1)
    sequence = detect_candle_sequence(cv2, np, image[:, 40:660], (10, 612))
    assert sequence is not None
    bounds = time_axis_candle_centers(cv2, np, image, sequence, 40)
    assert bounds == pytest.approx((22, 680), abs=0.5)
    clipped = time_axis_candle_centers(cv2, np, image[:, :668], sequence, 40)
    assert clipped == pytest.approx((22, 666), abs=0.5)
    padded = CandleSequence(
        sequence.candles + (None,) * 5, sequence.pitch, sequence.x_start
    )
    assert time_axis_candle_centers(cv2, np, image, padded, 40) == pytest.approx(
        (22, 680), abs=0.5
    )


@pytest.mark.parametrize("quality", [100, 95, 80])
@pytest.mark.parametrize("scale", [1.0, 0.75])
def test_lattice_and_prices_survive_jpeg_overlays_and_resize(quality, scale):
    image, closes = _chart(overlays=True)
    image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    _, payload = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    image = cv2.imdecode(payload, cv2.IMREAD_COLOR)
    sequence = detect_candle_sequence(cv2, np, image, (22 * scale, 680 * scale))
    assert sequence is not None
    assert sequence.count == 48
    assert abs(sequence.pitch - 14 * scale) < 0.15
    for i, candle in enumerate(sequence.candles):
        if candle is not None:
            assert candle.high <= candle.body_top <= candle.body_bottom <= candle.low
            assert abs(candle.close - closes[i] * scale) < image.shape[0] * 0.025
    assert sum(c is not None for c in sequence.candles) >= 42
    # The remote PnL label is not the high of a candle beneath it.
    assert all(c.high > 350 * scale for c in sequence.candles[12:19] if c is not None)


def test_real_wick_display_uses_measured_height_and_search_retains_close():
    image, _ = _chart()
    sequence = detect_candle_sequence(cv2, np, image, (22, 680))
    assert sequence is not None
    extracted = extract_sequence_points(
        sequence,
        ChartRegionDetection(ChartRegion(0, 700, 0, 850), 0.82, "colored_content"),
        48,
    )
    feature = build_feature_point_window_feature(extracted.points, window_size=48)
    display = project_feature_input_pattern(
        feature.vector, image_points=extracted.points
    )
    assert display[26] > feature.vector[26 * 4] + 0.1
    assert display[26] < 0.6  # A real wick in the low region is not the global high.
    assert max(display[39:]) == pytest.approx(1)


def test_attached_wick_does_not_cross_empty_space_to_a_label():
    stem = np.zeros(600, dtype=bool)
    stem[80:100] = True
    stem[470:535] = True
    assert attached_stem_bounds(stem, 490, 520) == (470, 534)


def test_long_missing_candle_run_is_not_confidently_interpolated():
    image, _ = _chart()
    image[:, 22 + 15 * 14 - 6 : 22 + 30 * 14 + 6] = (40, 32, 26)
    assert detect_candle_sequence(cv2, np, image, (22, 680)) is None


@pytest.mark.local_regression
@pytest.mark.parametrize("filename", ["qnt_1h.jpg", "nmr_1h.jpg"])
def test_local_phone_chart_survives_compression_and_cropped_axes(filename):
    path = Path("testImg") / filename
    if not path.exists():
        pytest.skip(f"local chart fixture unavailable: {path}")
    original = path.read_bytes()
    image = cv2.imdecode(np.frombuffer(original, np.uint8), cv2.IMREAD_COLOR)
    variants = [original]
    for quality in (95, 85):
        _, payload = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
        variants.append(payload.tobytes())
    height, width = image.shape[:2]
    cropped = image[: round(height * 0.89), : round(width * 0.91)]
    _, payload = cv2.imencode(".png", cropped)
    cropped_bytes = payload.tobytes()
    assert (
        LocalChartImageValidator().validate(cropped_bytes).kind
        == ChartImageKind.CANDLESTICK
    )
    variants.append(cropped_bytes)
    meta = ExtractedChartMetadata(None, CandleInterval.ONE_HOUR, None, [])
    results = [
        ImageShapeExtractor().extract_shape_points(meta, data, None)
        for data in variants
    ]
    assert all(r.is_usable for r in results)
    counts = [r.quality.candle_count_estimate for r in results]
    assert max(counts) - min(counts) <= max(2, round(min(counts) * 0.035))
    assert len({len(r.points) for r in results}) == 1
    displays = []
    for result in results:
        feature = build_feature_point_window_feature(
            result.points, window_size=len(result.points)
        )
        display = project_feature_input_pattern(
            feature.vector, image_points=result.points
        )
        assert min(display[-6:]) > 0.45
        assert max(display[: len(display) // 2]) < 0.55
        displays.append(resample_series(display, 120))
    assert max(np.mean(np.abs(np.array(v) - displays[0])) for v in displays[1:]) < 0.07
