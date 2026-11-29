from app.chart_interpretation.metadata.models import ExtractedChartMetadata
from app.core.monitoring import observed_stage
from app.market_data.models import ResolvedMarketSymbol
from app.query_preparation.assembly import QueryFeatureAssembler
from app.query_preparation.models import PreparationFailure, PreparedQuery
from app.query_preparation.source import QuerySourceResolver


class QueryPreparationService:
    """Coordinate source resolution and query feature assembly."""

    def __init__(
        self,
        *,
        source_resolver: QuerySourceResolver,
        feature_assembler: QueryFeatureAssembler,
    ) -> None:
        self._source_resolver = source_resolver
        self._feature_assembler = feature_assembler

    @observed_stage("query_preparation")
    def prepare(
        self,
        *,
        metadata: ExtractedChartMetadata,
        market_symbol: ResolvedMarketSymbol | None,
        image_bytes: bytes | None,
    ) -> PreparedQuery | PreparationFailure:
        source = self._source_resolver.resolve(
            metadata=metadata,
            market_symbol=market_symbol,
            image_bytes=image_bytes,
        )
        if isinstance(source, PreparationFailure):
            return source
        return self._feature_assembler.assemble(source)


__all__ = [
    "PreparationFailure",
    "PreparedQuery",
    "QueryPreparationService",
]
