from typing import Protocol

from app.candle_features.models import WindowFeature
from app.shared.enums import CandleInterval
from app.similarity_search.models import CandidateSegment, SearchOptions


class CandidateSearchRepository(Protocol):
    def search(
        self,
        query_feature: WindowFeature,
        interval: CandleInterval,
        options: SearchOptions,
    ) -> list[CandidateSegment]: ...


class FeatureTableNotFoundError(RuntimeError):
    pass


class SearchIndexNotReadyError(RuntimeError):
    pass
