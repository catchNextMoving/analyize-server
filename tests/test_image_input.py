import pytest

from app.chart_interpretation.image.image_input import (
    ImageInputViolation,
    validate_image_input,
)


def test_image_input_rejects_bytes_above_limit() -> None:
    with pytest.raises(ImageInputViolation) as exc_info:
        validate_image_input(
            b"x" * 9,
            max_bytes=8,
            max_pixels=12_000_000,
            max_dimension=4096,
        )

    assert exc_info.value.code == "IMAGE_TOO_LARGE"


def test_image_input_rejects_png_dimensions_above_limit() -> None:
    image_bytes = bytearray(24)
    image_bytes[:8] = b"\x89PNG\r\n\x1a\n"
    image_bytes[16:20] = (4097).to_bytes(4, "big")
    image_bytes[20:24] = (1).to_bytes(4, "big")

    with pytest.raises(ImageInputViolation) as exc_info:
        validate_image_input(
            bytes(image_bytes),
            max_bytes=1024,
            max_pixels=12_000_000,
            max_dimension=4096,
        )

    assert exc_info.value.code == "IMAGE_DIMENSIONS_TOO_LARGE"


def test_image_input_rejects_unsupported_signature() -> None:
    with pytest.raises(ImageInputViolation) as exc_info:
        validate_image_input(
            b"not-an-image",
            max_bytes=1024,
            max_pixels=12_000_000,
            max_dimension=4096,
            content_type="image/png",
        )

    assert exc_info.value.code == "UNSUPPORTED_IMAGE_FORMAT"


def test_image_input_rejects_content_type_mismatch() -> None:
    image_bytes = bytearray(24)
    image_bytes[:8] = b"\x89PNG\r\n\x1a\n"
    image_bytes[16:20] = (1).to_bytes(4, "big")
    image_bytes[20:24] = (1).to_bytes(4, "big")

    with pytest.raises(ImageInputViolation) as exc_info:
        validate_image_input(
            bytes(image_bytes),
            max_bytes=1024,
            max_pixels=12_000_000,
            max_dimension=4096,
            content_type="image/jpeg",
        )

    assert exc_info.value.code == "IMAGE_CONTENT_TYPE_MISMATCH"


@pytest.mark.parametrize(
    "content_type", [None, "", "application/octet-stream", "image/png"]
)
def test_image_input_accepts_compatible_png_content_types(
    content_type: str | None,
) -> None:
    image_bytes = bytearray(24)
    image_bytes[:8] = b"\x89PNG\r\n\x1a\n"
    image_bytes[16:20] = (1).to_bytes(4, "big")
    image_bytes[20:24] = (1).to_bytes(4, "big")

    validate_image_input(
        bytes(image_bytes),
        max_bytes=1024,
        max_pixels=12_000_000,
        max_dimension=4096,
        content_type=content_type,
    )
