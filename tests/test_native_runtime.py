import sys
from types import ModuleType

import pytest

from app.core.native_runtime import (
    NativeRuntimeConfigurationError,
    configure_opencv_threads,
)


def _fake_cv2(*, applied_threads: int | None = None) -> tuple[ModuleType, list[int]]:
    module = ModuleType("cv2")
    calls: list[int] = []

    def set_num_threads(value: int) -> None:
        calls.append(value)

    def get_num_threads() -> int:
        if applied_threads is not None:
            return applied_threads
        return calls[-1]

    module.setNumThreads = set_num_threads
    module.getNumThreads = get_num_threads
    return module, calls


def test_opencv_defaults_are_left_untouched() -> None:
    assert configure_opencv_threads(None) is None


def test_explicit_opencv_threads_are_applied_and_verified(monkeypatch) -> None:
    fake_cv2, calls = _fake_cv2()
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)

    assert configure_opencv_threads(2) == 2
    assert calls == [2]


def test_opencv_thread_mismatch_fails_startup(monkeypatch) -> None:
    fake_cv2, _calls = _fake_cv2(applied_threads=1)
    monkeypatch.setitem(sys.modules, "cv2", fake_cv2)

    with pytest.raises(
        NativeRuntimeConfigurationError,
        match="did not apply",
    ):
        configure_opencv_threads(2)
