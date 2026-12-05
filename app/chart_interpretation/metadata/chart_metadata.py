import re
from datetime import datetime, timezone

from app.chart_interpretation.image.image_input import detect_image_dimensions
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.contracts.search import AnalysisSearchRequest, DateRange, WarningMessage
from app.shared.enums import CandleInterval, WarningCode
from app.shared.symbol_hints import USDT_PAIR, without_symbol_exclusions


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
        prompt = request.prompt_text or ""
        file_context = " ".join(
            value for value in (request.image_ref, image_filename) if value
        )
        text_context = f"{prompt} {file_context}"
        warnings = _image_quality_warnings(image_bytes)
        return ExtractedChartMetadata(
            symbol=request.symbol
            or (source_chart.symbol if source_chart else None)
            or _extract_symbol(f"{without_symbol_exclusions(prompt)} {file_context}"),
            interval=request.interval
            or (source_chart.interval if source_chart else None)
            or _extract_interval(text_context),
            date_range=request.date_range
            or (source_chart.date_range if source_chart else None)
            or _extract_date_range(text_context),
            warnings=warnings,
            instrument_name=source_chart.instrument_name if source_chart else None,
            asset_class=source_chart.asset_class if source_chart else None,
            instrument_type=source_chart.instrument_type if source_chart else None,
            product_form=source_chart.product_form if source_chart else None,
            exchange=source_chart.exchange if source_chart else None,
            chart_type=source_chart.chart_type if source_chart else None,
            confidence=source_chart.confidence if source_chart else None,
            visible_time_ticks=tuple(source_chart.visible_time_ticks)
            if source_chart
            else (),
            candle_count_hint=None,
            date_range_is_inferred=source_chart.date_range_is_inferred
            if source_chart
            else False,
        )


def _extract_symbol(text: str) -> str | None:
    match = USDT_PAIR.search(text)
    return match.group().upper() if match else None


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
    try:
        start = datetime.fromisoformat(matches[0]).replace(tzinfo=timezone.utc)
        end = datetime.fromisoformat(matches[1]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if end <= start:
        return None
    return DateRange(start_time=start, end_time=end)


def _image_quality_warnings(image_bytes: bytes | None) -> list[WarningMessage]:
    if not image_bytes:
        return []
    dimensions = detect_image_dimensions(image_bytes)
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
