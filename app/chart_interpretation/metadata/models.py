from dataclasses import dataclass

from app.contracts.search import DateRange, WarningMessage
from app.shared.enums import CandleInterval, ProductForm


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
    # Independent of request, filename and prompt hints. Populated by pixel readers.
    image_instrument_visible: bool = False
    image_interval_visible: bool = False

    @property
    def image_metadata_visible(self) -> bool:
        return self.image_instrument_visible and self.image_interval_visible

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
