import logging
from pathlib import Path
from uuid import uuid4

logger = logging.getLogger(__name__)

_DEBUG_TOP_BAR_BOTTOM_RATIO = 0.18
_DEBUG_TIMEFRAME_BAR_TOP_RATIO = 0.25
_DEBUG_TIMEFRAME_BAR_BOTTOM_RATIO = 0.31
_DEBUG_X_AXIS_TOP_RATIO = 0.69
_DEBUG_X_AXIS_BOTTOM_RATIO = 0.76


def write_debug_images(cv2, image, debug_dir: str | Path | None) -> list[str]:
    """Write optional OCR artifacts without affecting metadata extraction."""
    if debug_dir is None:
        return []
    try:
        return _write_debug_images(cv2, image, Path(debug_dir))
    except Exception:
        logger.warning("OCR debug image output failed", exc_info=True)
        return []


def _write_debug_images(cv2, image, debug_dir: Path) -> list[str]:
    directory = debug_dir / f"ocr-{uuid4().hex}"
    directory.mkdir(parents=True, exist_ok=False)
    height, width = image.shape[:2]
    crops = {
        "top_bar.jpg": image[0 : int(height * _DEBUG_TOP_BAR_BOTTOM_RATIO), 0:width],
        "timeframe_bar.jpg": image[
            int(height * _DEBUG_TIMEFRAME_BAR_TOP_RATIO) : int(
                height * _DEBUG_TIMEFRAME_BAR_BOTTOM_RATIO
            ),
            0:width,
        ],
        "x_axis.jpg": image[
            int(height * _DEBUG_X_AXIS_TOP_RATIO) : int(
                height * _DEBUG_X_AXIS_BOTTOM_RATIO
            ),
            0:width,
        ],
    }
    paths: list[str] = []
    for name, crop in crops.items():
        path = directory / name
        if not cv2.imwrite(str(path), crop):
            raise OSError(f"failed to write OCR debug image: {name}")
        paths.append(str(path))
    return paths


__all__ = ["write_debug_images"]
