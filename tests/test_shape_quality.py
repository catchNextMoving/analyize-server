from app.chart_interpretation.shape.shape_quality import ImageExtractionQuality


def test_shape_quality_accepts_exact_threshold() -> None:
    quality = ImageExtractionQuality(
        chart_region_detected=True,
        quality_score=0.35,
    )

    assert quality.is_usable is True


def test_shape_quality_rejects_value_below_threshold() -> None:
    quality = ImageExtractionQuality(
        chart_region_detected=True,
        quality_score=0.349999,
    )

    assert quality.is_usable is False


def test_shape_quality_accepts_high_quality_layout_fallback() -> None:
    quality = ImageExtractionQuality(
        chart_region_method="layout_fallback",
        chart_region_fallback_used=True,
        quality_score=0.9,
    )

    assert quality.chart_region_detected is False
    assert quality.is_usable is True


def test_shape_quality_rejects_high_score_without_region() -> None:
    quality = ImageExtractionQuality(quality_score=0.9)

    assert quality.is_usable is False
