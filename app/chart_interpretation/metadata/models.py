from dataclasses import dataclass

from app.contracts.search import DateRange, WarningMessage
from app.shared.enums import CandleInterval, ProductForm

ALIGNED_CANDLE_DATE_RANGE_REASON = (
    "local OCR time ticks aligned to visible candle centers"
)


@dataclass(frozen=True)
class ExtractedChartMetadata:
    symbol: str | None
    interval: CandleInterval | None
    date_range: DateRange | None
    warnings: list[WarningMessage]
    instrument_name: str | None = None
    asset_class: str | None = None
    instrument_type: str | None = None
    product_form: ProductForm | None = None
    exchange: str | None = None
    chart_type: str | None = None
    confidence: float | None = None
    uncertain_fields: tuple[str, ...] = ()
    visible_time_ticks: tuple[str, ...] = ()
    candle_count_hint: int | None = None
    date_range_is_inferred: bool = False
    date_range_inference_reason: str | None = None

    @property
    def missing_fields(self) -> list[str]:
        missing: list[str] = []
        if not self.symbol:
            missing.append("symbol")
        if self.interval is None:
            missing.append("interval")
        if self.date_range is None:
            missing.append("date_range")
        return missing
