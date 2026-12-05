from dataclasses import replace

import cv2
import numpy as np
import pytest

from app.chart_interpretation.image import preprocessing
from app.chart_interpretation.image.candle_sequence import detect_candle_sequence
from app.chart_interpretation.image.chart_region import (
    ChartRegion,
    ChartRegionDetection,
)
from app.chart_interpretation.image.histogram_panel import (
    confirms_wider_price_track,
    detect_histogram_price_panel,
    extend_price_panel_sequence,
    recover_volume_aligned_ends,
)
from app.chart_interpretation.image.preprocessing import ImageCandlePreprocessing


def _price_volume_image(*, lower="bars", show_prices=True, quality=68):
    height, width = 390, 620
    image = np.full((height, width, 3), (44, 38, 31), dtype=np.uint8)
    close = np.rint(157 + 115 * np.sin(np.arange(48) * 0.14)).astype(int)
    for i, y in enumerate(close):
        x = 13 + i * 12
        opening = close[i - 1] if i else y + 9
        color = (137, 181, 35) if y < opening else (87, 66, 240)
        if show_prices and i not in (23, 24):
            high, low = min(y, opening) - 9, max(y, opening) + 11
            cv2.line(image, (x, high), (x, low), color, 1)
            cv2.rectangle(
                image, (x - 4, min(opening, y)), (x + 4, max(opening, y)), color, -1
            )
        if lower == "bars":
            bar_height = 9 + (11 * i) % 48
            cv2.rectangle(image, (x - 4, 377 - bar_height), (x + 4, 377), color, -1)
    if lower == "guide": cv2.rectangle(image, (9, 344), (580, 377), (137, 181, 35), -1)  # fmt: skip # noqa: E701
    _, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return cv2.imdecode(encoded, cv2.IMREAD_COLOR), close


@pytest.mark.parametrize("quality", [55, 85])
def test_compressed_volume_panel_has_a_separate_price_track(quality):
    image, closes = _price_volume_image(quality=quality)
    panel = detect_histogram_price_panel(cv2, np, image)
    assert panel is not None
    edge, sequence = panel.edge, panel.prices
    assert max(closes) + 10 < edge < 322
    assert sequence.count >= 45
    for index in (23, 24):
        slot = round((13 + index * 12 - sequence.x_start) / sequence.pitch)
        assert sequence.candles[slot] is None
    pipeline = ImageCandlePreprocessing(cv2, np, image)
    observed = pipeline.candle_sequence()
    assert observed is not None
    offset = pipeline.region_detection().region.y_start
    assert all(c.low + offset < edge for c in observed.candles if c)
    values = [
        (
            round((c.x + pipeline.region_detection().region.x_start - 13) / 12),
            c.close + offset,
        )
        for c in observed.candles
        if c
    ]
    assert sum(abs(y - closes[i]) <= 5 for i, y in values) >= 36


def test_isolated_panel_restores_only_visible_terminal_prices():
    image, _ = _price_volume_image()
    edge = detect_histogram_price_panel(cv2, np, image).edge
    panel = image[:edge].copy()
    panel[:, 570:] = (44, 38, 31)
    cropped = detect_candle_sequence(cv2, np, panel, (25, 565))
    assert cropped is not None
    extended = extend_price_panel_sequence(cv2, np, panel, cropped)
    assert extended.candles[0].x == pytest.approx(13, abs=0.7)
    assert extended.candles[-1].x == pytest.approx(565, abs=0.7)
    assert extended.count == cropped.count + 1


@pytest.mark.parametrize("mark", ["body", "plus", "missing", "shifted_volume"])
def test_terminal_body_needs_both_price_and_volume_evidence(mark):
    image, closes = _price_volume_image()
    edge = detect_histogram_price_panel(cv2, np, image).edge
    price = image[:edge].copy()
    x, y = 13, int(closes[0])
    if mark in ("plus", "missing"):
        price[:, x - 5 : x + 6] = (44, 38, 31)
        if mark == "plus":
            cv2.line(price, (x, y - 6), (x, y + 6), (137, 181, 35), 1)
            cv2.line(price, (x - 3, y), (x + 3, y), (137, 181, 35), 1)
    current = detect_candle_sequence(cv2, np, price, (25, 577))
    assert current is not None
    centers = frozenset({x + 6 if mark == "shifted_volume" else x})
    result = recover_volume_aligned_ends(cv2, np, price, current, centers)
    if mark == "body":
        assert result.candles[0].x == pytest.approx(x, abs=0.7)
        assert result.candles[0].close == pytest.approx(y, abs=3)
        assert result.candles[1:] == current.candles
    else: assert result is current  # fmt: skip # noqa: E701


@pytest.mark.parametrize("mark", ["bare_volume", "stem", "plus", "covered_dash"])
def test_last_volume_bar_and_annotation_do_not_extend_the_price_interval(mark):
    image, _ = _price_volume_image()
    panel = image[: detect_histogram_price_panel(cv2, np, image).edge].copy()
    current = detect_candle_sequence(cv2, np, panel, (25, 565))
    x, y = 577, current.candles[-1].close
    background, ink = (44, 38, 31), (87, 66, 240)
    panel[:, x - 5 :] = background
    # The last-price guide belongs to the preceding real candle.
    start = round(current.candles[-1].x) + 7
    for px in range(start, panel.shape[1] - 3, 7): cv2.line(panel, (px, y), (px + 3, y), (181, 181, 181), 1)  # fmt: skip # noqa: E701
    if mark == "covered_dash": cv2.rectangle(panel, (start, y - 1), (start + 3, y + 1), background, -1)  # fmt: skip # noqa: E701
    if mark != "bare_volume": cv2.line(panel, (x, y - 3), (x, y + 15), ink, 1)  # fmt: skip # noqa: E701
    if mark == "plus": cv2.line(panel, (x - 2, y), (x + 2, y), ink, 1)  # fmt: skip # noqa: E701
    result = recover_volume_aligned_ends(cv2, np, panel, current, {13, x})
    assert result.candles[-current.count :] == current.candles
    if result.count > current.count:
        assert result.count == current.count + 1
        assert result.candles[0].x == pytest.approx(13, abs=0.7)


def test_content_crop_restores_price_candles_at_the_original_frame_coordinates(
    monkeypatch,
):
    image, _ = _price_volume_image(lower="none")
    region = ChartRegion(0, image.shape[0], 154, image.shape[1])
    monkeypatch.setattr(preprocessing, "detect_regular_candles", lambda *args: None)
    monkeypatch.setattr(
        preprocessing,
        "detect_chart_region",
        lambda *args: ChartRegionDetection(region, 0.82, "colored_content"),
    )
    monkeypatch.setattr(
        preprocessing,
        "_legacy_visible_candle_x_range",
        lambda *args, **kwargs: (157, 577),
    )
    pipeline = ImageCandlePreprocessing(cv2, np, image)
    detection = pipeline.region_detection()
    assert detection.method == "wider_price_track"
    assert detection.region.x_start == 0
    sequence = pipeline.candle_sequence()
    assert sequence.count == 48
    assert sequence.candles[0].x == pytest.approx(13, abs=0.7)
    assert sequence.candles[-1].x == pytest.approx(577, abs=0.7)
    assert pipeline.candle_sequence() is sequence


def test_wider_track_must_agree_with_prices_in_the_shared_interval():
    image, _ = _price_volume_image()
    histogram = detect_histogram_price_panel(cv2, np, image)
    wider = histogram.prices
    current = replace(
        wider, x_start=wider.x_start + 7 * wider.pitch, candles=wider.candles[7:-5]
    )
    assert confirms_wider_price_track(np, wider, current, 0, 0, histogram.edge)
    assert not confirms_wider_price_track(np, wider, current, 0, 35, histogram.edge)
    assert not confirms_wider_price_track(
        np, wider, current, wider.pitch * 0.5, 0, histogram.edge
    )
    assert not confirms_wider_price_track(np, wider, wider, 0, 0, histogram.edge)


@pytest.mark.parametrize(
    ("lower", "show_prices"), [("bars", False), ("guide", True), ("none", True)]
)
def test_histogram_detection_requires_two_independent_tracks(lower, show_prices):
    image, _ = _price_volume_image(lower=lower, show_prices=show_prices)
    assert detect_histogram_price_panel(cv2, np, image) is None
