from fastapi import APIRouter

from app.schemas.analysis import AnalysisSearchRequest, AnalysisSearchResponse
from app.services.analysis_service import create_analysis_service

router = APIRouter(prefix="/analysis", tags=["analysis"])


@router.post("/search", response_model=AnalysisSearchResponse)
async def search_analysis(request: AnalysisSearchRequest) -> AnalysisSearchResponse:
    service = create_analysis_service()
    return service.search(request)
