import re
from dataclasses import dataclass
from datetime import datetime, timezone

from app.domain.enums import CandleInterval, ProductForm, WarningCode
from app.schemas.analysis import AnalysisSearchRequest, DateRange, WarningMessage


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


class ChartMetadataExtractor:
    """Extracts chart-identifying metadata before DB lookup.

    The baseline implementation trusts structured fields from Spring first and
    only uses lightweight text hints from prompt/filename as a fallback. Pixel
    OCR can replace this class without changing the search pipeline.
    """

    def extract(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> ExtractedChartMetadata:
        source_chart = request.source_chart
        text_context = " ".join(
            value
            for value in (request.prompt_text, request.image_ref, image_filename)
            if value
        )
        warnings = _image_quality_warnings(image_bytes)
        return ExtractedChartMetadata(
            symbol=request.symbol or (source_chart.symbol if source_chart else None) or _extract_symbol(text_context),
            interval=request.interval or (source_chart.interval if source_chart else None) or _extract_interval(text_context),
            date_range=request.date_range or (source_chart.date_range if source_chart else None) or _extract_date_range(text_context),
            warnings=warnings,
            instrument_name=source_chart.instrument_name if source_chart else None,
            asset_class=source_chart.asset_class if source_chart else None,
            instrument_type=source_chart.instrument_type if source_chart else None,
            product_form=source_chart.product_form if source_chart else None,
            exchange=source_chart.exchange if source_chart else None,
            chart_type=source_chart.chart_type if source_chart else None,
            confidence=source_chart.confidence if source_chart else None,
            visible_time_ticks=tuple(source_chart.visible_time_ticks) if source_chart else (),
            candle_count_hint=None,
            date_range_is_inferred=source_chart.date_range_is_inferred if source_chart else False,
        )


def _extract_symbol(text: str) -> str | None:
    match = re.search(r"(?<![A-Z0-9])([A-Z]{2,12}USDT)(?![A-Z0-9])", text.upper())
    return match.group(1) if match else None


def _extract_interval(text: str) -> CandleInterval | None:
    match = re.search(
        r"(?<![A-Za-z0-9])(5m|15m|30m|1h|4h|1d|3d|1w)(?![A-Za-z0-9])",
        text,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    return CandleInterval(match.group(1).lower())


def _extract_date_range(text: str) -> DateRange | None:
    matches = re.findall(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)", text)
    if len(matches) < 2:
        return None
    start = datetime.fromisoformat(matches[0]).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(matches[1]).replace(tzinfo=timezone.utc)
    if end <= start:
        return None
    return DateRange(start_time=start, end_time=end)


def _image_quality_warnings(image_bytes: bytes | None) -> list[WarningMessage]:
    if not image_bytes:
        return []
    dimensions = _detect_image_dimensions(image_bytes)
    if dimensions is None:
        return []
    width, height = dimensions
    if width < 640 or height < 360:
        return [
            WarningMessage(
                code=WarningCode.LOW_IMAGE_QUALITY,
                message=f"image resolution is low: {width}x{height}",
            )
        ]
    return []


def _detect_image_dimensions(image_bytes: bytes) -> tuple[int, int] | None:
    if image_bytes.startswith(b"\x89PNG\r\n\x1a\n") and len(image_bytes) >= 24:
        width = int.from_bytes(image_bytes[16:20], "big")
        height = int.from_bytes(image_bytes[20:24], "big")
        return width, height
    if image_bytes.startswith(b"\xff\xd8"):
        return _jpeg_dimensions(image_bytes)
    return None


def _jpeg_dimensions(image_bytes: bytes) -> tuple[int, int] | None:
    index = 2
    while index + 9 < len(image_bytes):
        if image_bytes[index] != 0xFF:
            index += 1
            continue
        marker = image_bytes[index + 1]
        index += 2
        if marker in {0xD8, 0xD9}:
            continue
        if index + 2 > len(image_bytes):
            return None
        length = int.from_bytes(image_bytes[index:index + 2], "big")
        if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
            if index + 7 > len(image_bytes):
                return None
            height = int.from_bytes(image_bytes[index + 3:index + 5], "big")
            width = int.from_bytes(image_bytes[index + 5:index + 7], "big")
            return width, height
        index += length
    return None
