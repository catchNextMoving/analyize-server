from pathlib import Path

import pytest

from app.chart_interpretation.metadata.chart_ocr_debug import write_debug_images


def test_debug_sink_uses_unique_request_directories(tmp_path: Path) -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    image = np.zeros((100, 200, 3), dtype=np.uint8)

    first_paths = write_debug_images(cv2, image, tmp_path)
    second_paths = write_debug_images(cv2, image, tmp_path)

    assert len(first_paths) == 3
    assert len(second_paths) == 3
    assert set(first_paths).isdisjoint(second_paths)


def test_debug_sink_is_best_effort_when_directory_creation_fails(
    tmp_path: Path,
) -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    blocked_path = tmp_path / "not-a-directory"
    blocked_path.write_text("file", encoding="utf-8")
    image = np.zeros((100, 200, 3), dtype=np.uint8)

    paths = write_debug_images(cv2, image, blocked_path)

    assert paths == []


def test_debug_sink_is_best_effort_when_image_write_fails(tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    image = np.zeros((100, 200, 3), dtype=np.uint8)

    class FailingCv2:
        @staticmethod
        def imwrite(path, crop):
            return False

    paths = write_debug_images(FailingCv2(), image, tmp_path)

    assert paths == []
