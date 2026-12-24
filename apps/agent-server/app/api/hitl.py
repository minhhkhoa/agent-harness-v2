#//- api endpoint xử lý duyệt hoặc từ chối thao tác hitl đang tạm dừng (POST /api/agent/resume)
from fastapi import APIRouter, Depends, Request

from app.core.errors import ConfigError
from app.core.security import verify_client_api_key
from app.runtime.graph_schemas import ResumeRequest, ResumeResponse
from app.runtime.hitl import RedisApprovalStore, ToolRunnerFn, resolve_hitl_decision

router = APIRouter(
    prefix="/api/agent",
    tags=["hitl"],
    dependencies=[Depends(verify_client_api_key)],
)


def get_approval_store(request: Request) -> RedisApprovalStore:
    #//- lấy RedisApprovalStore từ app.state, fail-fast nếu chưa cấu hình redis
    store: RedisApprovalStore | None = getattr(request.app.state, "approval_store", None)
    if store is None:
        raise ConfigError("hitl approval store is not configured; check REDIS_URL")
    return store


def get_hitl_tool_runner(request: Request) -> ToolRunnerFn:
    #//- lấy tool runner phục vụ resume sau khi approve, fail-fast nếu chưa gắn executor
    runner: ToolRunnerFn | None = getattr(request.app.state, "hitl_tool_runner", None)
    if runner is None:
        raise ConfigError("hitl tool runner is not configured")
    return runner


@router.post("/resume", response_model=ResumeResponse)
async def resume_hitl(
    payload: ResumeRequest,
    approval_store: RedisApprovalStore = Depends(get_approval_store),
    tool_runner: ToolRunnerFn = Depends(get_hitl_tool_runner),
) -> ResumeResponse:
    #//- tiếp tục thực thi tool đã tạm dừng khi approve hoặc hủy gọn gàng khi reject
    return await resolve_hitl_decision(
        payload,
        approval_store=approval_store,
        tool_runner=tool_runner,
    )
