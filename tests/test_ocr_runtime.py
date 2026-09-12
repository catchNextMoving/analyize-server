import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import ModuleType

import pytest

from app.chart_interpretation.metadata.ocr_runtime import (
    OcrExecutionFailed,
    RapidOcrEngine,
    RapidOcrEnginePool,
    get_rapid_ocr_engine,
    get_rapid_ocr_engine_pool,
)
from app.core.config import Settings
from app.core.deadline import search_operation_deadline
from app.core.monitoring import SearchMonitoring, monitoring_scope


class FakeRapidOCR:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, _image):
        self.calls += 1
        return FakeRapidOcrOutput()


class FakeRapidOcrOutput:
    boxes = ("box",)
    txts = ("BTCUSDT",)
    scores = (0.9,)


class FakeEmptyRapidOcrOutput:
    boxes = None
    txts = None
    scores = None


class FakeSessionOptions:
    intra_op_num_threads = 2
    inter_op_num_threads = 1


class FakeOrtSession:
    def get_session_options(self):
        return FakeSessionOptions()


class FakeRapidOcrSessionWrapper:
    session = FakeOrtSession()


class FakeRapidOcrComponent:
    session = FakeRapidOcrSessionWrapper()


class ObservableFakeRapidOCR(FakeRapidOCR):
    text_det = FakeRapidOcrComponent()
    text_cls = FakeRapidOcrComponent()
    text_rec = FakeRapidOcrComponent()


def test_rapid_ocr_engine_reuses_one_model_instance() -> None:
    engine_instance = FakeRapidOCR()
    factory_calls = []

    def factory():
        factory_calls.append(True)
        return engine_instance

    engine = RapidOcrEngine(factory)

    engine.run(object())
    engine.run(object())

    assert factory_calls == [True]
    assert engine_instance.calls == 2


def test_rapid_ocr_engine_is_singleton_for_one_process_configuration() -> None:
    get_rapid_ocr_engine.cache_clear()
    try:
        assert get_rapid_ocr_engine(2, 1) is get_rapid_ocr_engine(2, 1)
    finally:
        get_rapid_ocr_engine.cache_clear()


def test_rapid_ocr_engine_pool_is_singleton_for_one_process_configuration() -> None:
    get_rapid_ocr_engine_pool.cache_clear()
    try:
        first = get_rapid_ocr_engine_pool(2, 4, 1)
        assert first is get_rapid_ocr_engine_pool(2, 4, 1)
    finally:
        get_rapid_ocr_engine_pool.cache_clear()


def test_rapid_ocr_engine_pool_runs_independent_engines_concurrently() -> None:
    inference_barrier = Barrier(2)
    created_engines = []

    class ConcurrentRapidOCR(FakeRapidOCR):
        def __call__(self, image):
            inference_barrier.wait(timeout=2)
            return super().__call__(image)

    def factory():
        engine = ConcurrentRapidOCR()
        created_engines.append(engine)
        return engine

    pool = RapidOcrEnginePool(2, factory)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(pool.run, (object(), object())))

    assert results == [
        [("box", "BTCUSDT", 0.9)],
        [("box", "BTCUSDT", 0.9)],
    ]
    assert len(created_engines) == 2
    assert [engine.calls for engine in created_engines] == [1, 1]


def test_rapid_ocr_engine_pool_times_out_while_all_slots_are_busy() -> None:
    inference_started = Event()
    release_inference = Event()

    class BlockingRapidOCR(FakeRapidOCR):
        def __call__(self, image):
            inference_started.set()
            if not release_inference.wait(timeout=2):
                raise RuntimeError("test inference was not released")
            return super().__call__(image)

    pool = RapidOcrEnginePool(1, BlockingRapidOCR)
    with ThreadPoolExecutor(max_workers=1) as executor:
        active_call = executor.submit(pool.run, object())
        assert inference_started.wait(timeout=2)
        try:
            with (
                search_operation_deadline(0.01),
                pytest.raises(
                    OcrExecutionFailed,
                    match="local OCR exceeded the search time budget",
                ),
            ):
                pool.run(object())
        finally:
            release_inference.set()
        assert active_call.result(timeout=2) == [("box", "BTCUSDT", 0.9)]


def test_rapid_ocr_engine_pool_returns_slot_after_inference_failure() -> None:
    class BrokenRapidOCR:
        def __call__(self, _image):
            raise RuntimeError("provider internals")

    pool = RapidOcrEnginePool(1, BrokenRapidOCR)

    for _ in range(2):
        with pytest.raises(OcrExecutionFailed, match="local OCR execution failed"):
            pool.run(object())


def test_rapid_ocr_engine_normalizes_current_output_contract() -> None:
    engine = RapidOcrEngine(lambda: lambda _image: FakeRapidOcrOutput())

    assert engine.run(object()) == [("box", "BTCUSDT", 0.9)]


def test_rapid_ocr_engine_normalizes_empty_output() -> None:
    engine = RapidOcrEngine(lambda: lambda _image: FakeEmptyRapidOcrOutput())

    assert engine.run(object()) == []


def test_rapid_ocr_engine_translates_runtime_failure() -> None:
    class BrokenRapidOCR:
        def __call__(self, _image):
            raise RuntimeError("provider internals")

    engine = RapidOcrEngine(BrokenRapidOCR)

    with pytest.raises(OcrExecutionFailed, match="local OCR execution failed"):
        engine.run(object())


def test_rapid_ocr_engine_passes_explicit_onnx_thread_settings(monkeypatch) -> None:
    captured_params = []
    module = ModuleType("rapidocr")

    class CapturingRapidOCR:
        def __init__(self, *, params):
            captured_params.append(params)

    module.RapidOCR = CapturingRapidOCR
    monkeypatch.setitem(sys.modules, "rapidocr", module)
    engine = RapidOcrEngine(
        onnx_intra_op_threads=2,
        onnx_inter_op_threads=1,
    )

    engine.open()

    assert captured_params == [
        {
            "EngineConfig.onnxruntime.intra_op_num_threads": 2,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        }
    ]


def test_rapid_ocr_engine_preserves_rapidocr_defaults(monkeypatch) -> None:
    captured_params = []
    module = ModuleType("rapidocr")

    class CapturingRapidOCR:
        def __init__(self, *, params):
            captured_params.append(params)

    module.RapidOCR = CapturingRapidOCR
    monkeypatch.setitem(sys.modules, "rapidocr", module)

    RapidOcrEngine().open()

    assert captured_params == [None]


def test_ocr_runtime_records_separate_initialization_lock_and_inference_stages() -> (
    None
):
    monitoring = SearchMonitoring(Settings(search_repository_backend="memory"))
    engine = RapidOcrEngine(lambda: FakeRapidOCR())

    with monitoring_scope(monitoring):
        engine.run(object())
        engine.run(object())

    registry = monitoring.registry
    assert (
        registry.get_sample_value(
            "search_stage_duration_seconds_count",
            {"flow": "other", "stage": "ocr_engine_initialization", "outcome": "ok"},
        )
        == 1
    )
    assert (
        registry.get_sample_value(
            "search_stage_duration_seconds_count",
            {"flow": "other", "stage": "ocr_inference_lock_wait", "outcome": "ok"},
        )
        == 2
    )
    assert (
        registry.get_sample_value(
            "search_stage_duration_seconds_count",
            {"flow": "other", "stage": "ocr_inference", "outcome": "ok"},
        )
        == 2
    )


def test_ocr_engine_pool_records_wait_and_active_slot_metrics() -> None:
    monitoring = SearchMonitoring(
        Settings(search_repository_backend="memory", ocr_engine_pool_size=2)
    )
    observed_active_slots = []

    class ObservingRapidOCR(FakeRapidOCR):
        def __call__(self, image):
            observed_active_slots.append(
                monitoring.registry.get_sample_value("search_ocr_engines_active")
            )
            return super().__call__(image)

    pool = RapidOcrEnginePool(2, ObservingRapidOCR)

    with monitoring_scope(monitoring):
        pool.run(object())

    registry = monitoring.registry
    assert registry.get_sample_value("search_ocr_engine_pool_size") == 2
    assert observed_active_slots == [1]
    assert registry.get_sample_value("search_ocr_engines_active") == 0
    assert (
        registry.get_sample_value(
            "search_stage_duration_seconds_count",
            {"flow": "other", "stage": "ocr_engine_pool_wait", "outcome": "ok"},
        )
        == 1
    )


def test_ocr_runtime_exposes_observed_onnx_session_settings() -> None:
    monitoring = SearchMonitoring(Settings(search_repository_backend="memory"))
    engine = RapidOcrEngine(lambda: ObservableFakeRapidOCR())

    with monitoring_scope(monitoring):
        engine.open()

    for component in ("det", "cls", "rec"):
        assert (
            monitoring.registry.get_sample_value(
                "search_runtime_threads",
                {
                    "runtime": "onnxruntime",
                    "component": component,
                    "setting": "intra_op_num_threads",
                },
            )
            == 2
        )
        assert (
            monitoring.registry.get_sample_value(
                "search_runtime_threads",
                {
                    "runtime": "onnxruntime",
                    "component": component,
                    "setting": "inter_op_num_threads",
                },
            )
            == 1
        )
