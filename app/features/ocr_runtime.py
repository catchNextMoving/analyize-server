from collections.abc import Callable
from functools import lru_cache
from threading import Lock
from typing import Any

from app.core.deadline import SearchDeadlineExceeded, remaining_timeout_seconds


class OcrRuntimeError(RuntimeError):
    """Expected local OCR dependency or execution failure."""


class OcrDependencyUnavailable(OcrRuntimeError):
    pass


class OcrExecutionFailed(OcrRuntimeError):
    pass


class RapidOcrEngine:
    """Lazily owns one RapidOCR model instance and serializes inference access."""

    def __init__(self, engine_factory: Callable[[], Any] | None = None) -> None:
        self._engine_factory = engine_factory
        self._engine: Any | None = None
        self._open_lock = Lock()
        self._inference_lock = Lock()

    def open(self) -> Any:
        if self._engine is not None:
            return self._engine
        with self._open_lock:
            if self._engine is None:
                factory = self._engine_factory or _rapid_ocr_factory()
                try:
                    self._engine = factory()
                except Exception as exc:
                    raise OcrDependencyUnavailable(
                        "local OCR engine could not be initialized"
                    ) from exc
        return self._engine

    def run(self, image: Any) -> list[tuple[Any, str, float]]:
        engine = self.open()
        try:
            lock_timeout = remaining_timeout_seconds(59.0)
        except SearchDeadlineExceeded as exc:
            raise OcrExecutionFailed(
                "local OCR exceeded the search time budget"
            ) from exc
        if not self._inference_lock.acquire(timeout=lock_timeout):
            raise OcrExecutionFailed("local OCR exceeded the search time budget")
        try:
            return _normalized_ocr_result(engine(image))
        except Exception as exc:
            raise OcrExecutionFailed("local OCR execution failed") from exc
        finally:
            self._inference_lock.release()


def _normalized_ocr_result(result: Any) -> list[tuple[Any, str, float]]:
    try:
        boxes = result.boxes
        txts = result.txts
        scores = result.scores
    except AttributeError as exc:
        raise TypeError("unsupported RapidOCR output") from exc

    if boxes is None and txts is None and scores is None:
        return []
    if boxes is None or txts is None or scores is None:
        raise TypeError("incomplete RapidOCR output")
    return list(zip(boxes, txts, scores, strict=True))


def _rapid_ocr_factory() -> Callable[[], Any]:
    try:
        from rapidocr import RapidOCR
    except ImportError as exc:
        raise OcrDependencyUnavailable("rapidocr is required for local OCR") from exc
    return RapidOCR


@lru_cache(maxsize=1)
def get_rapid_ocr_engine() -> RapidOcrEngine:
    return RapidOcrEngine()
