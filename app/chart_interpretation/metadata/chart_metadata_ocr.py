import logging
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from time import perf_counter

from app.chart_interpretation.image.candle_sequence import (
    detect_candle_sequence,
    time_axis_candle_centers,
)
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
from app.chart_interpretation.metadata.models import (
    ALIGNED_CANDLE_DATE_RANGE_REASON,
    ExtractedChartMetadata,
)
from app.chart_interpretation.metadata.ocr_runtime import (
    OcrRunner,
    OcrRuntimeError,
    get_rapid_ocr_engine,
)
from app.contracts.search import AnalysisSearchRequest, DateRange, WarningMessage
from app.core.deadline import current_request_id
from app.market_data.policy import normalize_exchange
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
    debug_images: tuple[str, ...] = ()
    warnings: tuple[WarningMessage, ...] = ()
    date_range_reason: str = "local OCR x-axis tick interpolation"
    exchange: str | None = None


class LocalChartMetadataExtractor(ChartMetadataExtractor):
    """Extracts chart metadata with local OpenCV/OCR and rule parsing.

    Structured request fields and lightweight filename/prompt hints still win.
    OCR fills missing fields and leaves OpenAI as a higher-cost fallback option.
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

        symbol = fallback.symbol or (local.symbol if symbol_is_usable else None)
        same_symbol = symbol_is_usable and (
            not fallback.symbol or fallback.symbol.upper() == local.symbol
        )
        exchange = fallback.exchange
        if (
            same_symbol
            and local.exchange
            and fallback.asset_class in (None, "unknown", "crypto")
            and not normalize_exchange(exchange)
        ):
            exchange = local.exchange
        use_local_instrument = (
            same_symbol
            and fallback.asset_class in (None, "unknown", local.asset_class)
            and fallback.instrument_type in (None, "unknown", local.instrument_type)
            and fallback.product_form in (None, ProductForm.UNKNOWN, local.product_form)
        )
        interval = fallback.interval or (local.interval if interval_is_usable else None)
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
            warnings=warnings,
            instrument_name=fallback.instrument_name,
            asset_class=(local.asset_class if use_local_instrument else None)
            or fallback.asset_class,
            instrument_type=(local.instrument_type if use_local_instrument else None)
            or fallback.instrument_type,
            product_form=(local.product_form if use_local_instrument else None)
            or fallback.product_form,
            exchange=exchange,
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
                local.date_range_reason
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
        raw_ocr_result = (ocr_engine or get_rapid_ocr_engine()).run(image)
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
    symbol_candidates = chart_ocr_candidates.symbol_candidates(
        ocr_candidates, image.shape[0], image.shape[1]
    )
    asset_class, instrument_type, product_form = (
        chart_ocr_candidates.classify_instrument(
            ocr_candidates, symbol_candidates[0] if symbol_candidates else None
        )
    )
    interval_candidates = chart_ocr_candidates.interval_candidates(
        ocr_candidates, image.shape[0], image
    )
    selected_mobile_interval = None
    if not interval_candidates:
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
        ocr_candidates, image.shape[0], default_timezone, image_width=image.shape[1]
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
    date_range_reason = "local OCR x-axis tick interpolation"
    if (
        interval is not None
        and symbol is not None
        and asset_class != "equity"
        and time_ticks
    ):
        sequence = preprocessing.candle_sequence()
        region = preprocessing.region_detection().region
        if sequence is None and candle_x_range is None and len(time_ticks) >= 2:
            sequence = detect_candle_sequence(
                cv2,
                np,
                image[region.y_start : region.y_end, region.x_start : region.x_end],
                None,
            )
        if sequence is not None:
            first, last = time_axis_candle_centers(
                cv2, np, image[region.y_start : region.y_end], sequence, region.x_start
            )
            clipped = None
            if len(time_ticks) == 1:
                clipped = chart_time_axis.clipped_time_tick(
                    ocr_candidates,
                    time_ticks[0],
                    interval,
                    first,
                    last,
                    sequence.pitch,
                    image.shape[1],
                )
            grid_range = chart_time_axis.candle_grid_date_range(
                time_ticks, interval, first, last, sequence.pitch, clipped
            )
            if grid_range is not None:
                date_range = grid_range
                if clipped is not None: time_ticks = [clipped, *time_ticks]  # fmt: skip # noqa: E701
                date_range_reason = ALIGNED_CANDLE_DATE_RANGE_REASON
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
        exchange=chart_ocr_candidates.qualified_title_exchange(
            ocr_candidates, symbol_candidates, image.shape
        )
        if asset_class != "equity"
        else None,
        instrument_type=instrument_type,
        product_form=product_form,
        debug_images=tuple(debug_images),
        date_range_reason=date_range_reason,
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
