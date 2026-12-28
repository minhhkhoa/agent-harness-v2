#//- api thống kê usage token và lượt gọi llm theo project, tenant và khoảng thời gian
from fastapi import APIRouter, Depends, Query, Request

from app.analytics.usage_store import RedisUsageStore, UsageReportResponse
from app.core.enums import DEFAULT_TENANT_ID
from app.core.errors import ConfigError
from app.core.security import verify_client_api_key

router = APIRouter(
    prefix="/api/agent",
    tags=["usage"],
    dependencies=[Depends(verify_client_api_key)],
)


def get_usage_store(request: Request) -> RedisUsageStore:
    #//- lấy RedisUsageStore từ app.state, fail-fast nếu chưa khởi tạo redis
    store: RedisUsageStore | None = getattr(request.app.state, "usage_store", None)
    if store is None:
        raise ConfigError("usage store is not configured; check REDIS_URL")
    return store


@router.get("/usage", response_model=UsageReportResponse)
async def get_usage(
    project_code: str = Query(..., min_length=1),
    tenant_id: str = Query(default=DEFAULT_TENANT_ID),
    start_date: str | None = Query(default=None, description="định dạng YYYY-MM-DD"),
    end_date: str | None = Query(default=None, description="định dạng YYYY-MM-DD"),
    month: str | None = Query(default=None, description="định dạng YYYY-MM"),
    store: RedisUsageStore = Depends(get_usage_store),
) -> UsageReportResponse:
    #//- trả báo cáo token/llm_calls cô lập đúng project_code và tenant_id (hoặc all)
    return await store.get_usage(
        project_code=project_code,
        tenant_id=tenant_id,
        start_date=start_date,
        end_date=end_date,
        month=month,
    )
