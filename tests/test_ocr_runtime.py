import pytest

from app.chart_interpretation.metadata.ocr_runtime import (
    OcrExecutionFailed,
    RapidOcrEngine,
)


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
