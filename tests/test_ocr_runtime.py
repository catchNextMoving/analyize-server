import sys
from types import ModuleType

import pytest

from app.chart_interpretation.metadata.ocr_runtime import (
    OcrExecutionFailed,
    RapidOcrEngine,
    get_rapid_ocr_engine,
)
from app.core.config import Settings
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
