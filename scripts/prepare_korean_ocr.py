"""Cache the pinned RapidOCR Korean recognizer before serving requests."""

from pathlib import Path

import rapidocr
from rapidocr import EngineType, LangRec, ModelType, OCRVersion
from rapidocr.inference_engine.base import FileInfo
from rapidocr.utils.download_models import download_task
from rapidocr.utils.typings import TaskType

if __name__ == "__main__":
    download_task(
        Path(rapidocr.__file__).parent / "models",
        FileInfo(
            EngineType.ONNXRUNTIME,
            OCRVersion.PPOCRV5,
            TaskType.REC,
            LangRec.KOREAN,
            ModelType.MOBILE,
        ),
    )
