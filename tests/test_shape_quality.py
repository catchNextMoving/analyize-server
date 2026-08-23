from app.features.shape_quality import ImageExtractionQuality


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
