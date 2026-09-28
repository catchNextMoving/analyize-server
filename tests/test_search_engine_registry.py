import pytest

from app.contracts.search import AnalysisSearchRequest
from app.similarity_search.adapters.memory import InMemoryCandidateSearchRepository
from app.similarity_search.engine_registry import (
    SearchEngineNotRegisteredError,
    SearchEngineRegistry,
    SearchEngineRuntime,
)
from app.similarity_search.ranking import RankingService


def test_contract_accepts_extensible_engine_ids_without_listing_experiments() -> None:
    request = AnalysisSearchRequest(
        request_id="registry-contract",
        search_pipeline_version="candidate.engine-3",
    )

    assert request.search_pipeline_version == "candidate.engine-3"


@pytest.mark.parametrize("engine_id", ["V2", "bad engine", "_hidden", ""])
def test_contract_rejects_invalid_engine_ids(engine_id: str) -> None:
    with pytest.raises(ValueError):
        AnalysisSearchRequest(
            request_id="registry-contract",
            search_pipeline_version=engine_id,
        )


def test_registry_has_only_explicitly_registered_runtimes() -> None:
    runtime = SearchEngineRuntime(
        InMemoryCandidateSearchRepository(),
        RankingService(),
    )
    registry = SearchEngineRegistry({"v1": runtime})

    assert registry.require("v1") is runtime
    with pytest.raises(SearchEngineNotRegisteredError):
        registry.require("v2")
