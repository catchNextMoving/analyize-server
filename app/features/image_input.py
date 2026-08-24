from dataclasses import dataclass


@dataclass(frozen=True)
class ImageInputViolation(ValueError):
    code: str
    message: str

    def __str__(self) -> str:
        return self.message


def validate_image_input(
    image_bytes: bytes,
    *,
    max_bytes: int,
    max_pixels: int,
    max_dimension: int,
    content_type: str | None = None,
) -> None:
    if len(image_bytes) > max_bytes:
        raise ImageInputViolation(
            code="IMAGE_TOO_LARGE",
            message=f"image must not exceed {max_bytes} bytes",
        )

    image_format = detect_image_format(image_bytes)
    if image_format is None:
        raise ImageInputViolation(
            code="UNSUPPORTED_IMAGE_FORMAT",
            message="image must be a JPEG or PNG file",
        )

    expected_content_type = {
        "jpeg": "image/jpeg",
        "png": "image/png",
    }[image_format]
    normalized_content_type = (content_type or "").split(";", 1)[0].strip().lower()
    if normalized_content_type not in {
        "",
        "application/octet-stream",
        expected_content_type,
    }:
        raise ImageInputViolation(
            code="IMAGE_CONTENT_TYPE_MISMATCH",
            message=(
                "image Content-Type does not match its file signature: "
                f"expected {expected_content_type}"
            ),
        )

    dimensions = detect_image_dimensions(image_bytes)
    if dimensions is None:
        raise ImageInputViolation(
            code="INVALID_IMAGE",
            message="image header is incomplete or malformed",
        )
    width, height = dimensions
    if width <= 0 or height <= 0:
        raise ImageInputViolation(
            code="INVALID_IMAGE_DIMENSIONS",
            message="image dimensions must be greater than zero",
        )
    if width > max_dimension or height > max_dimension or width * height > max_pixels:
        raise ImageInputViolation(
            code="IMAGE_DIMENSIONS_TOO_LARGE",
            message=(
                "image dimensions exceed the search server limit: "
                f"{width}x{height}"
            ),
        )


def detect_image_format(image_bytes: bytes) -> str | None:
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if image_bytes.startswith(b"\xff\xd8"):
        return "jpeg"
    return None


def detect_image_dimensions(image_bytes: bytes) -> tuple[int, int] | None:
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n") and len(image_bytes) >= 24:
        width = int.from_bytes(image_bytes[16:20], "big")
        height = int.from_bytes(image_bytes[20:24], "big")
        return width, height
    if image_bytes.startswith(b"\xff\xd8"):
        return _jpeg_dimensions(image_bytes)
    return None


def _jpeg_dimensions(image_bytes: bytes) -> tuple[int, int] | None:
    index = 2
    while index + 9 < len(image_bytes):
        if image_bytes[index] != 0xFF:
            index += 1
            continue
        marker = image_bytes[index + 1]
        index += 2
        if marker in {0xD8, 0xD9}:
            continue
        if index + 2 > len(image_bytes):
            return None
        segment_length = int.from_bytes(image_bytes[index:index + 2], "big")
        if segment_length < 2:
            return None
        if marker in {
            0xC0,
            0xC1,
            0xC2,
            0xC3,
            0xC5,
            0xC6,
            0xC7,
            0xC9,
            0xCA,
            0xCB,
            0xCD,
            0xCE,
            0xCF,
        }:
            if index + 7 > len(image_bytes):
                return None
            height = int.from_bytes(image_bytes[index + 3:index + 5], "big")
            width = int.from_bytes(image_bytes[index + 5:index + 7], "big")
            return width, height
        index += segment_length
    return None
