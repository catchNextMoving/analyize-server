from app.core.monitoring import observed_stage
from app.features.chart_metadata import ExtractedChartMetadata
from app.features.chart_shape import ImageShapeExtractor
from app.repositories.market_data import MarketDataRepository
from app.services.market_symbol_resolver import ResolvedMarketSymbol
from app.services.query_feature_assembler import QueryFeatureAssembler
from app.services.query_preparation_models import (
    PreparationFailure,
    PreparedQuery,
)
from app.services.query_source_resolver import QuerySourceResolver


class QueryPreparationService:
    """Coordinate source resolution and query feature assembly."""

    def __init__(
        self,
        *,
        market_data: MarketDataRepository,
        image_shape_extractor: ImageShapeExtractor,
        db_min_coverage_ratio: float,
        db_start_tolerance_intervals: int,
    ) -> None:
        self._source_resolver = QuerySourceResolver(
            market_data=market_data,
            image_shape_extractor=image_shape_extractor,
            db_min_coverage_ratio=db_min_coverage_ratio,
            db_start_tolerance_intervals=db_start_tolerance_intervals,
        )
        self._feature_assembler = QueryFeatureAssembler()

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
