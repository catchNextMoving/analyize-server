from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import ValidationError

from app.schemas.analysis import AnalysisSearchRequest, AnalysisSearchResponse
from app.services.analysis_service import create_analysis_service

router = APIRouter(prefix="/analysis", tags=["analysis"])
searches_router = APIRouter(tags=["analysis"])


@router.post("/search", response_model=AnalysisSearchResponse)
async def search_analysis(request: AnalysisSearchRequest) -> AnalysisSearchResponse:
    service = create_analysis_service()
    return service.search(request)


@searches_router.post("/searches", response_model=AnalysisSearchResponse)
async def create_search(
    request: str = Form(...),
    image: UploadFile | None = File(default=None),
) -> AnalysisSearchResponse:
    try:
        parsed_request = AnalysisSearchRequest.model_validate_json(request)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail="invalid request json") from exc

    image_bytes = await image.read() if image is not None else None
    image_filename = image.filename if image is not None else None
    service = create_analysis_service()
    return service.search(
        parsed_request,
        image_bytes=image_bytes,
        image_filename=image_filename,
    )
