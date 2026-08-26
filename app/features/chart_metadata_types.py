from dataclasses import dataclass
from datetime import datetime
from statistics import mean


@dataclass(frozen=True)
class OcrTextCandidate:
    text: str
    confidence: float
    box: tuple[tuple[float, float], ...]

    @property
    def center_x(self) -> float:
        return mean(point[0] for point in self.box)

    @property
    def center_y(self) -> float:
        return mean(point[1] for point in self.box)


@dataclass(frozen=True)
class ParsedTimeTick:
    raw_text: str
    timestamp: datetime
    confidence: float
    center_x: float


__all__ = ["OcrTextCandidate", "ParsedTimeTick"]
