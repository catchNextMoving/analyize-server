from collections.abc import Sequence

from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.contracts.search import WarningMessage
from app.shared.enums import MissingFieldCode, WarningCode


def metadata_clarification_fields(
    metadata: ExtractedChartMetadata,
) -> list[MissingFieldCode]:
    missing_fields: list[MissingFieldCode] = []
    if not metadata.symbol:
        missing_fields.append(MissingFieldCode.SYMBOL)
    if metadata.interval is None:
        missing_fields.append(MissingFieldCode.TIMEFRAME)
    if metadata.date_range is None:
        # Public clarification fields intentionally do not expose the internal
        # date_range name. Without either a date range or an image, the caller
        # must provide an image so the query pattern can be reconstructed.
        missing_fields.append(MissingFieldCode.IMAGE)
    return missing_fields


def with_missing_chart_metadata_warning(
    warnings: Sequence[WarningMessage] = (),
) -> list[WarningMessage]:
    if any(
        warning.code == WarningCode.MISSING_CHART_METADATA for warning in warnings
    ):
        return list(warnings)
    return [
        *warnings,
        WarningMessage(code=WarningCode.MISSING_CHART_METADATA),
    ]
