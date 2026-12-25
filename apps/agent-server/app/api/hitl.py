#//- api endpoint xử lý duyệt hoặc từ chối thao tác hitl đang tạm dừng (POST /api/agent/resume)
import logging

from fastapi import APIRouter, Depends, Request

from app.core.context import ExecutionContext
from app.core.errors import ConfigError
from app.core.security import verify_client_api_key
from app.memory.contract import MemoryMessage, MemoryProvider
from app.runtime.graph_schemas import ResumeRequest, ResumeResponse
from app.runtime.hitl import RedisApprovalStore, ToolRunnerFn, resolve_hitl_decision

logger = logging.getLogger(__name__)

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
    request: Request,
    approval_store: RedisApprovalStore = Depends(get_approval_store),
    tool_runner: ToolRunnerFn = Depends(get_hitl_tool_runner),
) -> ResumeResponse:
    #//- tiếp tục thực thi tool đã tạm dừng khi approve hoặc hủy gọn gàng khi reject
    result = await resolve_hitl_decision(
        payload,
        approval_store=approval_store,
        tool_runner=tool_runner,
    )
    #//- ghi kết quả duyệt/từ chối vào lịch sử hội thoại redis để các lượt sau llm không tưởng thao tác còn chờ duyệt
    memory: MemoryProvider | None = getattr(request.app.state, "memory", None)
    if memory is not None and result.reply:
        try:
            ctx = ExecutionContext(
                project_code=payload.project_code,
                tenant_id=payload.tenant_id,
                session_id=payload.session_id,
                user_id=payload.decided_by,
            )
            action_note = (
                "Tôi đã bấm Phê duyệt thao tác vừa chờ xác nhận."
                if payload.decision == "approve"
                else "Tôi đã bấm Từ chối thao tác vừa chờ xác nhận."
            )
            await memory.append_messages(
                ctx,
                [
                    MemoryMessage(role="user", content=action_note),
                    MemoryMessage(role="assistant", content=result.reply),
                ],
            )
        except Exception:
            logger.exception(
                "failed to persist hitl resume result for project=%s tenant=%s session=%s approval=%s",
                payload.project_code,
                payload.tenant_id,
                payload.session_id,
                payload.approval_id,
            )
    return result
