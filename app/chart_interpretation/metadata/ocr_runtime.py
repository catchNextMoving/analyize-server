from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from queue import Empty, Queue
from threading import Lock
from typing import Any, Protocol

from app.chart_interpretation.metadata.korean_timeframe import read_outlined_timeframe
from app.core.deadline import SearchDeadlineExceeded, remaining_timeout_seconds
from app.core.monitoring import (
    measure_stage,
    record_ocr_engine_active,
    record_runtime_threads,
)


class OcrRuntimeError(RuntimeError):
    """Expected local OCR dependency or execution failure."""


class OcrDependencyUnavailable(OcrRuntimeError):
    pass


class OcrExecutionFailed(OcrRuntimeError):
    pass


class OcrRunner(Protocol):
    def run(self, image: Any) -> list[tuple[Any, str, float]]: ...


class RapidOcrEngine:
    """Lazily owns one RapidOCR model instance and serializes inference access."""

    def __init__(
        self,
        engine_factory: Callable[[], Any] | None = None,
        *,
        onnx_intra_op_threads: int | None = None,
        onnx_inter_op_threads: int | None = None,
    ) -> None:
        self._engine_factory = engine_factory
        self._onnx_intra_op_threads = onnx_intra_op_threads
        self._onnx_inter_op_threads = onnx_inter_op_threads
        self._engine: Any | None = None
        self._korean_engine: Any | None = None
        self._open_lock = Lock()
        self._inference_lock = Lock()

    def open(self) -> Any:
        if self._engine is not None:
            return self._engine
        with self._open_lock:
            if self._engine is None:
                try:
                    with measure_stage("ocr_engine_initialization"):
                        factory = self._engine_factory or _rapid_ocr_factory(
                            intra_op_threads=self._onnx_intra_op_threads,
                            inter_op_threads=self._onnx_inter_op_threads,
                        )
                        self._engine = factory()
                except OcrDependencyUnavailable:
                    raise
                except Exception as exc:
                    raise OcrDependencyUnavailable(
                        "local OCR engine could not be initialized"
                    ) from exc
                _record_applied_runtime_threads(self._engine)
        return self._engine

    def run(self, image: Any) -> list[tuple[Any, str, float]]:
        engine = self.open()
        try:
            lock_timeout = remaining_timeout_seconds(59.0)
        except SearchDeadlineExceeded as exc:
            raise OcrExecutionFailed(
                "local OCR exceeded the search time budget"
            ) from exc
        with measure_stage("ocr_inference_lock_wait"):
            if not self._inference_lock.acquire(timeout=lock_timeout):
                raise OcrExecutionFailed("local OCR exceeded the search time budget")
        try:
            with measure_stage("ocr_inference"):
                result = engine(image)
            records = _normalized_ocr_result(result)
            if self._engine_factory is None and any(
                "KRW" in text.upper() and box[0][1] < image.shape[0] * 0.2
                for box, text, _ in records
            ):
                import rapidocr

                model = (
                    Path(rapidocr.__file__).parent
                    / "models"
                    / "korean_PP-OCRv5_rec_mobile.onnx"
                )
                if model.is_file():
                    if self._korean_engine is None:
                        self._korean_engine = _rapid_ocr_factory(
                            intra_op_threads=self._onnx_intra_op_threads,
                            inter_op_threads=self._onnx_inter_op_threads,
                            korean_model=model,
                        )()
                    with measure_stage("ocr_inference"):
                        korean_records = _normalized_ocr_result(
                            self._korean_engine(image)
                        )
                    if korean_records:
                        records = read_outlined_timeframe(
                            image, korean_records, self._korean_engine.recognize_txt
                        )
            return records
        except Exception as exc:
            raise OcrExecutionFailed("local OCR execution failed") from exc
        finally:
            self._inference_lock.release()


class RapidOcrEnginePool:
    """Leases independent RapidOCR instances for bounded parallel inference."""

    def __init__(
        self,
        pool_size: int,
        engine_factory: Callable[[], Any] | None = None,
        *,
        onnx_intra_op_threads: int | None = None,
        onnx_inter_op_threads: int | None = None,
    ) -> None:
        if pool_size < 1:
            raise ValueError("pool_size must be greater than or equal to 1")
        self.pool_size = pool_size
        self._available: Queue[RapidOcrEngine] = Queue(maxsize=pool_size)
        for _ in range(pool_size):
            self._available.put_nowait(
                RapidOcrEngine(
                    engine_factory,
                    onnx_intra_op_threads=onnx_intra_op_threads,
                    onnx_inter_op_threads=onnx_inter_op_threads,
                )
            )

    def run(self, image: Any) -> list[tuple[Any, str, float]]:
        with measure_stage("ocr_engine_pool_wait"):
            try:
                timeout = remaining_timeout_seconds(59.0)
            except SearchDeadlineExceeded as exc:
                raise OcrExecutionFailed(
                    "local OCR exceeded the search time budget"
                ) from exc
            try:
                engine = self._available.get(timeout=timeout)
            except Empty as exc:
                raise OcrExecutionFailed(
                    "local OCR exceeded the search time budget"
                ) from exc

        record_ocr_engine_active(1)
        try:
            return engine.run(image)
        finally:
            record_ocr_engine_active(-1)
            self._available.put_nowait(engine)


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


def _rapid_ocr_factory(
    *,
    intra_op_threads: int | None,
    inter_op_threads: int | None,
    korean_model: Path | None = None,
) -> Callable[[], Any]:
    try:
        from rapidocr import RapidOCR
    except ImportError as exc:
        raise OcrDependencyUnavailable("rapidocr is required for local OCR") from exc
    params = {}
    if korean_model:
        from rapidocr import LangRec, ModelType, OCRVersion

        params.update(
            {
                "Rec.model_path": str(korean_model),
                "Rec.lang_type": LangRec.KOREAN,
                "Rec.ocr_version": OCRVersion.PPOCRV5,
                "Rec.model_type": ModelType.MOBILE,
            }
        )
    if intra_op_threads is not None:
        params["EngineConfig.onnxruntime.intra_op_num_threads"] = intra_op_threads
    if inter_op_threads is not None:
        params["EngineConfig.onnxruntime.inter_op_num_threads"] = inter_op_threads

    def create() -> Any:
        return RapidOCR(params=params or None)

    return create


def _record_applied_runtime_threads(engine: Any) -> None:
    try:
        import cv2

        record_runtime_threads(
            runtime="opencv",
            component="global",
            setting="num_threads",
            value=int(cv2.getNumThreads()),
        )
    except ImportError, AttributeError, TypeError, ValueError:
        pass

    for component, attribute in (
        ("det", "text_det"),
        ("cls", "text_cls"),
        ("rec", "text_rec"),
    ):
        try:
            wrapper = getattr(engine, attribute).session
            session = wrapper.session
            options = session.get_session_options()
            intra_op_threads = int(options.intra_op_num_threads)
            inter_op_threads = int(options.inter_op_num_threads)
        except AttributeError, TypeError, ValueError:
            continue
        record_runtime_threads(
            runtime="onnxruntime",
            component=component,
            setting="intra_op_num_threads",
            value=intra_op_threads,
        )
        record_runtime_threads(
            runtime="onnxruntime",
            component=component,
            setting="inter_op_num_threads",
            value=inter_op_threads,
        )


@lru_cache(maxsize=1)
def get_rapid_ocr_engine(
    onnx_intra_op_threads: int | None = None,
    onnx_inter_op_threads: int | None = None,
) -> RapidOcrEngine:
    return RapidOcrEngine(
        onnx_intra_op_threads=onnx_intra_op_threads,
        onnx_inter_op_threads=onnx_inter_op_threads,
    )


@lru_cache(maxsize=1)
def get_rapid_ocr_engine_pool(
    pool_size: int = 1,
    onnx_intra_op_threads: int | None = None,
    onnx_inter_op_threads: int | None = None,
) -> RapidOcrEnginePool:
    return RapidOcrEnginePool(
        pool_size,
        onnx_intra_op_threads=onnx_intra_op_threads,
        onnx_inter_op_threads=onnx_inter_op_threads,
    )
