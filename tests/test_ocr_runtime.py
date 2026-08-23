import pytest

from app.features.ocr_runtime import OcrExecutionFailed, RapidOcrEngine


class FakeRapidOCR:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, _image):
        self.calls += 1
        return [[("box", "BTCUSDT", 0.9)]], 0.01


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


def test_rapid_ocr_engine_translates_runtime_failure() -> None:
    class BrokenRapidOCR:
        def __call__(self, _image):
            raise RuntimeError("provider internals")

    engine = RapidOcrEngine(BrokenRapidOCR)

    with pytest.raises(OcrExecutionFailed, match="local OCR execution failed"):
        engine.run(object())
