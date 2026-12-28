#//- api thu thập feedback, thống kê csat và xuất golden dataset (json/jsonl)
import json
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from app.core.enums import DEFAULT_TENANT_ID
from app.core.errors import ConfigError
from app.core.security import verify_client_api_key
from app.feedback.schemas import (
    FeedbackCreateRequest,
    FeedbackListResponse,
    FeedbackRating,
    FeedbackRecord,
    FeedbackStore,
)

router = APIRouter(
    prefix="/api/agent",
    tags=["feedback"],
    dependencies=[Depends(verify_client_api_key)],
)


def get_feedback_store(request: Request) -> FeedbackStore:
    #//- lấy FeedbackStore từ app.state, fail-fast nếu chưa khởi tạo redis
    store: FeedbackStore | None = getattr(request.app.state, "feedback_store", None)
    if store is None:
        raise ConfigError("feedback store is not configured; check REDIS_URL")
    return store


@router.post("/feedback", response_model=FeedbackRecord, status_code=201)
async def create_feedback(
    payload: FeedbackCreateRequest,
    store: FeedbackStore = Depends(get_feedback_store),
) -> FeedbackRecord:
    #//- ghi nhận feedback up/down kèm reason hoặc corrected_answer và tự enrich từ trace snapshot
    return await store.create_feedback(payload)


@router.get("/feedback", response_model=FeedbackListResponse)
async def list_feedback(
    project_code: str = Query(..., min_length=1),
    tenant_id: str = Query(default=DEFAULT_TENANT_ID),
    rating: FeedbackRating | None = Query(default=None),
    has_correction: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    store: FeedbackStore = Depends(get_feedback_store),
) -> FeedbackListResponse:
    #//- liệt kê feedback cô lập theo project_code và tenant_id kèm chỉ số csat và phân trang
    return await store.list_feedback(
        project_code=project_code,
        tenant_id=tenant_id,
        rating=rating,
        has_correction=has_correction,
        limit=limit,
        offset=offset,
    )


@router.get("/feedback/export")
async def export_feedback_dataset(
    project_code: str = Query(..., min_length=1),
    tenant_id: str = Query(default=DEFAULT_TENANT_ID),
    export_format: Literal["json", "jsonl"] = Query(default="jsonl", alias="format"),
    rating: FeedbackRating | None = Query(default=None),
    only_with_correction: bool = Query(default=False),
    limit: int = Query(default=1000, ge=1, le=5000),
    store: FeedbackStore = Depends(get_feedback_store),
) -> Response:
    #//- xuất golden dataset dạng json hoặc jsonl tương thích trực tiếp với evals/
    cases = await store.export_golden_dataset(
        project_code=project_code,
        tenant_id=tenant_id,
        rating=rating,
        only_with_correction=only_with_correction,
        limit=limit,
    )
    safe_project = project_code.strip() or "project"
    safe_tenant = tenant_id.strip() or DEFAULT_TENANT_ID

    if export_format == "json":
        payload = [case.model_dump(mode="json") for case in cases]
        return JSONResponse(
            content=payload,
            headers={"Content-Disposition": f'attachment; filename="golden_{safe_project}_{safe_tenant}.json"'},
        )

    #//- xuất từng dòng jsonl giữ nguyên tiếng việt utf-8 để nạp thẳng vào python -m evals.run
    lines = [json.dumps(case.model_dump(mode="json"), ensure_ascii=False) for case in cases]
    body = ("\n".join(lines) + "\n") if lines else ""
    return Response(
        content=body,
        media_type="application/x-ndjson; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="golden_{safe_project}_{safe_tenant}.jsonl"'},
    )
