import logging
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from time import perf_counter

from app.chart_interpretation.image.image_candle_count import estimate_candle_count
from app.chart_interpretation.image.preprocessing import (
    ImageCandlePreprocessing,
    estimate_visible_candle_x_range,
)
from app.chart_interpretation.metadata import (
    chart_layout_recognition,
    chart_metadata_confidence,
    chart_ocr_candidates,
    chart_ocr_debug,
    chart_time_axis,
)
from app.chart_interpretation.metadata.chart_metadata import ChartMetadataExtractor
from app.chart_interpretation.metadata.chart_metadata_types import (
    OcrTextCandidate,
    ParsedTimeTick,
)
from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.chart_interpretation.metadata.ocr_runtime import (
    OcrRunner,
    OcrRuntimeError,
    get_rapid_ocr_engine,
)
from app.contracts.search import AnalysisSearchRequest, DateRange, WarningMessage
from app.core.deadline import current_request_id
from app.shared.enums import CandleInterval, ProductForm, WarningCode

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LocalMetadataExtraction:
    symbol: str | None
    interval: CandleInterval | None
    date_range: DateRange | None
    confidence: float
    symbol_candidates: tuple[OcrTextCandidate, ...]
    interval_candidates: tuple[OcrTextCandidate, ...]
    visible_time_ticks: tuple[ParsedTimeTick, ...]
    interval_confidence: float | None = None
    candle_count_hint: int | None = None
    asset_class: str | None = None
    instrument_type: str | None = None
    product_form: ProductForm | None = None
    exchange: str | None = None
    debug_images: tuple[str, ...] = ()
    warnings: tuple[WarningMessage, ...] = ()


class LocalChartMetadataExtractor(ChartMetadataExtractor):
    """Extracts chart metadata with local OpenCV/OCR and rule parsing.

    Structured source fields take precedence. Visible chart labels take
    precedence over incidental filename or prompt hints.
    """

    def __init__(
        self,
        fallback_extractor: ChartMetadataExtractor | None = None,
        default_timezone: str = "Asia/Seoul",
        min_confidence: float = 0.55,
        ocr_engine: OcrRunner | None = None,
    ) -> None:
        self.fallback_extractor = fallback_extractor or ChartMetadataExtractor()
        self.default_timezone = default_timezone
        self.min_confidence = min_confidence
        self.ocr_engine = ocr_engine

    def extract(
        self,
        request: AnalysisSearchRequest,
        image_bytes: bytes | None = None,
        image_filename: str | None = None,
    ) -> ExtractedChartMetadata:
        fallback = self.fallback_extractor.extract(
            request=request,
            image_bytes=image_bytes,
            image_filename=image_filename,
        )
        if not image_bytes:
            return fallback

        local = extract_local_chart_metadata(
            image_bytes=image_bytes,
            default_timezone=self.default_timezone,
            ocr_engine=self.ocr_engine,
        )
        warnings = [*fallback.warnings, *local.warnings]
        if local.confidence < self.min_confidence:
            warnings.append(
                WarningMessage(
                    code=WarningCode.LOW_METADATA_CONFIDENCE,
                    message=f"local OCR metadata confidence is low: {local.confidence:.2f}",
                )
            )

        symbol_is_usable = _local_symbol_confidence(local) >= self.min_confidence
        interval_is_usable = _local_interval_confidence(local) >= self.min_confidence
        date_range_is_usable = (
            _local_date_range_confidence(local) >= self.min_confidence
        )
        local_metadata_is_usable = any(
            (symbol_is_usable, interval_is_usable, date_range_is_usable)
        )

        source = request.source_chart
        symbol = (
            request.symbol
            or (source.symbol if source else None)
            or (local.symbol if symbol_is_usable else fallback.symbol)
        )
        visible_interval = interval_is_usable and bool(local.interval_candidates)
        interval = (
            request.interval
            or (source.interval if source else None)
            or (local.interval if visible_interval else fallback.interval)
            or (local.interval if interval_is_usable else None)
        )
        date_range = fallback.date_range or (
            local.date_range if date_range_is_usable else None
        )
        uncertain_fields = tuple(
            field
            for field, value in (
                ("symbol", symbol),
                ("interval", interval),
                ("date_range", date_range),
            )
            if value is None
        )
        return ExtractedChartMetadata(
            symbol=symbol,
            interval=interval,
            date_range=date_range,
            image_instrument_visible=symbol_is_usable,
            image_interval_visible=visible_interval,
            warnings=warnings,
            instrument_name=fallback.instrument_name,
            asset_class=fallback.asset_class
            or ((local.asset_class or "crypto") if symbol_is_usable else None),
            instrument_type=fallback.instrument_type
            or (local.instrument_type if symbol_is_usable else None),
            product_form=fallback.product_form
            or (local.product_form if symbol_is_usable else None),
            exchange=fallback.exchange or local.exchange,
            chart_type=fallback.chart_type,
            confidence=local.confidence,
            uncertain_fields=uncertain_fields,
            visible_time_ticks=tuple(
                tick.raw_text for tick in local.visible_time_ticks
            ),
            candle_count_hint=(
                local.candle_count_hint if local_metadata_is_usable else None
            ),
            date_range_is_inferred=(
                date_range_is_usable
                and local.date_range is not None
                and fallback.date_range is None
            ),
            date_range_inference_reason=(
                "local OCR x-axis tick interpolation"
                if (
                    date_range_is_usable
                    and local.date_range is not None
                    and fallback.date_range is None
                )
                else fallback.date_range_inference_reason
            ),
        )


def _local_symbol_confidence(local: LocalMetadataExtraction) -> float:
    if local.symbol is None:
        return 0.0
    normalized_symbol = local.symbol.upper().replace(" ", "")
    return max(
        (
            candidate.confidence
            for candidate in local.symbol_candidates
            if candidate.text.upper().replace(" ", "") == normalized_symbol
        ),
        default=0.0,
    )


def _local_interval_confidence(local: LocalMetadataExtraction) -> float:
    if local.interval is None:
        return 0.0
    if local.interval_confidence is not None:
        return local.interval_confidence
    return max(
        (
            candidate.confidence
            for candidate in local.interval_candidates
            if chart_ocr_candidates.parse_interval(candidate.text) == local.interval
        ),
        default=0.0,
    )


def _local_date_range_confidence(local: LocalMetadataExtraction) -> float:
    if local.date_range is None or len(local.visible_time_ticks) < 2:
        return 0.0
    return mean(tick.confidence for tick in local.visible_time_ticks)


def extract_local_chart_metadata(
    image_bytes: bytes,
    default_timezone: str = "Asia/Seoul",
    debug_dir: str | Path | None = None,
    ocr_engine: OcrRunner | None = None,
) -> LocalMetadataExtraction:
    started_at = perf_counter()
    try:
        return _extract_local_chart_metadata(
            image_bytes=image_bytes,
            default_timezone=default_timezone,
            debug_dir=debug_dir,
            ocr_engine=ocr_engine,
        )
    except Exception as exc:
        logger.warning(
            "Local OCR metadata processing failed",
            extra={
                "request_id": current_request_id(),
                "failure_stage": "local_ocr_metadata_processing",
                "error_type": type(exc).__name__,
                "elapsed_ms": round((perf_counter() - started_at) * 1000),
            },
        )
        return _failed_local_metadata("local OCR metadata extraction failed")


def _extract_local_chart_metadata(
    image_bytes: bytes,
    default_timezone: str = "Asia/Seoul",
    debug_dir: str | Path | None = None,
    ocr_engine: OcrRunner | None = None,
) -> LocalMetadataExtraction:
    try:
        import cv2
        import numpy as np
    except ImportError:
        return _failed_local_metadata("local OCR dependencies are unavailable")

    image_array = np.frombuffer(image_bytes, dtype=np.uint8)
    image = cv2.imdecode(image_array, cv2.IMREAD_COLOR)
    if image is None:
        return _failed_local_metadata(
            "OpenCV could not decode image for local OCR metadata extraction"
        )

    debug_images = chart_ocr_debug.write_debug_images(cv2, image, debug_dir)
    started_at = perf_counter()
    try:
        runner = ocr_engine or get_rapid_ocr_engine()
        raw_ocr_result = runner.run(image)
    except OcrRuntimeError as exc:
        logger.warning(
            "Local OCR metadata extraction failed",
            extra={
                "request_id": current_request_id(),
                "failure_stage": "local_ocr_metadata",
                "error_type": type(exc).__name__,
                "elapsed_ms": round((perf_counter() - started_at) * 1000),
            },
        )
        return _failed_local_metadata("local OCR metadata extraction failed")
    ocr_candidates = chart_ocr_candidates.parse_ocr_result(raw_ocr_result)
    candle_count_hint = chart_ocr_candidates.candle_count_badge_hint(
        ocr_candidates, image
    )
    asset_class, instrument_type, product_form = (
        chart_ocr_candidates.classify_instrument(ocr_candidates)
    )
    symbol_candidates = chart_ocr_candidates.symbol_candidates(
        ocr_candidates, image.shape[0]
    )
    if symbol_candidates and symbol_candidates[0].text.startswith(("E", "1")):
        title = symbol_candidates[0]
        text_region = chart_layout_recognition.text_after_pair_switch_icon(
            cv2, np, image, title
        )
        if text_region is not None:
            reread = chart_ocr_candidates.parse_ocr_result(runner.run(text_region))
            confirmed = [
                (item.text.upper().replace(" ", "").replace("/", ""), item.confidence)
                for item in reread
                if item.confidence >= 0.8
            ]
            if len(confirmed) == 1 and confirmed[0][0] in (title.text, title.text[1:]):
                symbol, confidence = confirmed[0]
                symbol_candidates[0] = OcrTextCandidate(
                    symbol, min(title.confidence, confidence), title.box
                )
            else: symbol_candidates = []  # fmt: skip # noqa: E701
    interval_candidates = chart_ocr_candidates.interval_candidates(
        ocr_candidates, image.shape[0], image
    )
    exchange, legend_interval = chart_ocr_candidates.chart_legend(
        ocr_candidates, image.shape[0]
    )
    if exchange: interval_candidates = [legend_interval] if legend_interval else []  # fmt: skip # noqa: E701
    selected_mobile_interval = None
    if not interval_candidates and asset_class == "equity":
        selected_mobile_interval = (
            chart_layout_recognition.selected_mobile_timeframe_candidate(cv2, np, image)
        )
        if selected_mobile_interval is not None:
            interval_candidates = [selected_mobile_interval]
    symbol = symbol_candidates[0].text.upper() if symbol_candidates else None
    interval = (
        chart_ocr_candidates.parse_interval(interval_candidates[0].text)
        if interval_candidates
        else None
    )

    interval_confidence = (
        interval_candidates[0].confidence if interval_candidates else None
    )
    time_ticks = chart_time_axis.visible_time_ticks(
        ocr_candidates, image.shape[0], default_timezone
    )
    preprocessing = ImageCandlePreprocessing(cv2, np, image)
    candle_x_range = estimate_visible_candle_x_range(
        cv2,
        np,
        image,
        preprocessing=preprocessing,
    )
    last_candle_x = candle_x_range[1] if candle_x_range is not None else None
    date_range = chart_time_axis.infer_visible_date_range(
        time_ticks,
        image.shape[1],
        interval,
        last_candle_x=last_candle_x,
    )
    if interval is None and date_range is not None and symbol is not None:
        candle_count_estimate = estimate_candle_count(
            cv2,
            np,
            image,
            preprocessing=preprocessing,
        )
        interval = chart_time_axis.infer_interval_from_date_range_and_candle_count(
            date_range, candle_count_estimate
        )
        if interval is not None:
            interval_confidence = chart_time_axis.inferred_interval_confidence(
                date_range,
                candle_count_estimate,
                interval,
                time_ticks,
            )
            date_range = chart_time_axis.infer_visible_date_range(
                time_ticks,
                image.shape[1],
                interval,
                last_candle_x=last_candle_x,
            )
    confidence = chart_metadata_confidence.metadata_confidence(
        symbol_candidates, interval_candidates, time_ticks, date_range
    )

    return LocalMetadataExtraction(
        symbol=symbol,
        interval=interval,
        date_range=date_range,
        confidence=confidence,
        symbol_candidates=tuple(symbol_candidates),
        interval_candidates=tuple(interval_candidates),
        visible_time_ticks=tuple(time_ticks),
        interval_confidence=interval_confidence,
        candle_count_hint=candle_count_hint,
        asset_class=asset_class,
        instrument_type=instrument_type,
        product_form=product_form,
        exchange=exchange,
        debug_images=tuple(debug_images),
    )


def _failed_local_metadata(message: str) -> LocalMetadataExtraction:
    return LocalMetadataExtraction(
        symbol=None,
        interval=None,
        date_range=None,
        confidence=0.0,
        symbol_candidates=(),
        interval_candidates=(),
        visible_time_ticks=(),
        candle_count_hint=None,
        warnings=(
            WarningMessage(
                code=WarningCode.METADATA_EXTRACTION_FAILED,
                message=message,
            ),
        ),
    )


__all__ = [
    "LocalChartMetadataExtractor",
    "LocalMetadataExtraction",
    "extract_local_chart_metadata",
]
