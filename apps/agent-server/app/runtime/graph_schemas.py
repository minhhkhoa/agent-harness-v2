#//- định nghĩa các pydantic schema contract và typeddict state dùng chung cho multi-agent graph (slice 7.1)
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field
from typing_extensions import TypedDict

from app.core.enums import DEFAULT_TENANT_ID
from app.routing.schemas import RoutingDecision

ExecutionTargetMode = Literal["direct_agent", "virtual_team"]
HandoffStatus = Literal["success", "error", "denied", "pending_approval"]
ApprovalStatus = Literal["pending_approval", "approved", "rejected", "expired"]
ApprovalDecision = Literal["approve", "reject"]

#//- danh sách 3 virtual worker built-in mặc định của slice 7
BUILTIN_VIRTUAL_WORKERS: tuple[str, ...] = (
    "web_researcher",
    "analyst",
    "image_analyst",
)


def _utc_now_iso() -> str:
    #//- trả về mốc thời gian utc chuẩn iso-8601
    return datetime.now(timezone.utc).isoformat()


class StructuredHandoff(BaseModel):
    #//- hợp đồng dữ liệu json có cấu trúc khi chuyển giao và báo cáo kết quả giữa supervisor và worker
    handoff_id: str = Field(default_factory=lambda: uuid4().hex)
    from_agent: str = Field(..., min_length=1)
    to_agent: str = Field(..., min_length=1)
    task: str = Field(..., min_length=1)
    result_summary: str = ""
    status: HandoffStatus = "success"
    selected_tools: list[str] = Field(default_factory=list)
    error: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=_utc_now_iso)


class PendingApproval(BaseModel):
    #//- bản ghi tạm dừng chờ người dùng duyệt tay (hitl) trước khi thực thi tool nhạy cảm hoặc destructive
    approval_id: str = Field(default_factory=lambda: uuid4().hex)
    project_code: str = Field(..., min_length=1)
    tenant_id: str = DEFAULT_TENANT_ID
    session_id: str = Field(..., min_length=1)
    trace_id: str = Field(..., min_length=1)
    user_id: str | None = None
    staff_id: str | None = None
    agent_id: str = Field(..., min_length=1)
    tool_name: str = Field(..., min_length=1)
    tool_arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    status: ApprovalStatus = "pending_approval"
    created_at: str = Field(default_factory=_utc_now_iso)
    decided_at: str | None = None
    decided_by: str | None = None


class ResumeRequest(BaseModel):
    #//- payload đầu vào cho endpoint POST /api/agent/resume khi người dùng duyệt hoặc từ chối hitl
    approval_id: str = Field(..., min_length=1)
    project_code: str = Field(..., min_length=1)
    tenant_id: str = DEFAULT_TENANT_ID
    session_id: str = Field(..., min_length=1)
    decision: ApprovalDecision
    decided_by: str | None = None
    comment: str = ""


class ResumeResponse(BaseModel):
    #//- kết quả trả về sau khi xử lý duyệt hoặc từ chối yêu cầu hitl
    approval_id: str
    status: ApprovalStatus
    tool_name: str
    tool_ok: bool = False
    reply: str = ""
    error: str | None = None
    decided_at: str | None = None
    decided_by: str | None = None


class TargetResolution(BaseModel):
    #//- kết quả phân giải hướng thực thi giữa direct_agent và virtual_team
    mode: ExecutionTargetMode
    primary_agent_id: str = Field(..., min_length=1)
    candidate_agent_ids: list[str] = Field(default_factory=list)
    virtual_worker_names: list[str] = Field(default_factory=list)
    skip_pre_rag: bool = False
    reason: str = ""


class AgentGraphState(TypedDict, total=False):
    #//- trạng thái dùng chung của dynamic stategraph cho cả direct_agent và virtual_team
    messages: list[dict[str, Any]]
    user_message: str
    routing_decision: RoutingDecision | None
    target_resolution: TargetResolution | None
    pre_rag_context: str | None
    handoffs: list[StructuredHandoff]
    pending_approval: PendingApproval | None
    final_reply: str
    should_stop: bool
    error: str | None
    turn_step_count: int
    max_steps: int
