#//- định nghĩa schema pydantic và protocol contract cho trace snapshot, feedback, csat và golden dataset
from datetime import datetime, timezone
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from app.core.enums import DEFAULT_TENANT_ID
from app.observability.trace import TraceRecord, TraceStep

FeedbackRating = Literal["up", "down"]


class TraceSnapshot(BaseModel):
    #//- bản chụp đầy đủ của 1 lượt chạy lưu trên redis để gắn kết chính xác với feedback
    trace_id: str
    session_id: str
    project_code: str
    tenant_id: str = DEFAULT_TENANT_ID
    channel: str = "api"
    agent_id: str | None = None
    user_id: str | None = None
    role_code: str | None = None
    mode: Literal["sync", "stream", "openai", "openai_stream"] = "sync"
    status: Literal["completed", "error", "forbidden"] = "completed"
    user_message: str = ""
    reply: str = ""
    model: str = ""
    tier_name: str = ""
    total_tokens: int = 0
    latency_ms: float = 0.0
    intent: str | None = None
    selected_tools: list[str] = Field(default_factory=list)
    called_tools: list[str] = Field(default_factory=list)
    hop_count: int = 0
    router_latency_ms: float | None = None
    error: str | None = None
    steps: list[TraceStep] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=timezone.utc))


#//- các tên bước nội bộ của runtime không tính là tool call thực tế
_INTERNAL_STEP_NAMES = frozenset(
    {"resolve_agent", "intent_routing", "build_prompt", "llm_invoke", "llm_stream"}
)


def build_trace_snapshot(record: TraceRecord, full_reply: str | None = None) -> TraceSnapshot:
    #//- trích xuất TraceSnapshot đầy đủ từ TraceRecord và câu trả lời hoàn chỉnh
    intent: str | None = None
    selected_tools: list[str] = []
    router_latency_ms: float | None = None
    called_tools: list[str] = []
    hop_count = 0

    for step in record.steps:
        meta = step.metadata or {}
        if step.name == "intent_routing":
            raw_intent = meta.get("intent")
            if isinstance(raw_intent, str) and raw_intent.strip():
                intent = raw_intent.strip()
            raw_selected = meta.get("selected_tools")
            if isinstance(raw_selected, list):
                selected_tools = [str(item) for item in raw_selected if str(item).strip()]
            raw_router_ms = meta.get("router_latency_ms")
            if isinstance(raw_router_ms, (int, float)):
                router_latency_ms = float(raw_router_ms)
        elif step.name not in _INTERNAL_STEP_NAMES:
            #//- các bước không thuộc runtime core được xem là lời gọi tool/worker phục vụ eval trajectory
            called_tools.append(step.name)
            hop_count += 1

    reply_text = full_reply if full_reply is not None else record.reply_preview
    return TraceSnapshot(
        trace_id=record.trace_id,
        session_id=record.session_id,
        project_code=record.project_code,
        tenant_id=record.tenant_id,
        channel=record.channel,
        agent_id=record.agent_id,
        user_id=record.user_id,
        role_code=record.role_code,
        mode=record.mode,
        status=record.status,
        user_message=record.user_message,
        reply=reply_text,
        model=record.model,
        tier_name=record.tier_name,
        total_tokens=record.total_tokens,
        latency_ms=record.latency_ms,
        intent=intent,
        selected_tools=selected_tools,
        called_tools=called_tools,
        hop_count=hop_count,
        router_latency_ms=router_latency_ms,
        error=record.error,
        steps=list(record.steps),
        created_at=record.created_at,
    )


class FeedbackCreateRequest(BaseModel):
    #//- payload gửi lên khi tạo feedback cho 1 lượt trả lời
    project_code: str = Field(..., min_length=1)
    tenant_id: str = Field(default=DEFAULT_TENANT_ID)
    trace_id: str = Field(..., min_length=1)
    rating: FeedbackRating
    reason: str | None = Field(default=None, max_length=2000)
    corrected_answer: str | None = Field(default=None, max_length=10000)
    user_id: str | None = None
    session_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class FeedbackRecord(BaseModel):
    #//- bản ghi feedback đã enrich từ TraceSnapshot (nếu có) và lưu trên redis
    feedback_id: str
    trace_id: str
    project_code: str
    tenant_id: str = DEFAULT_TENANT_ID
    rating: FeedbackRating
    reason: str | None = None
    corrected_answer: str | None = None
    user_id: str | None = None
    session_id: str | None = None
    agent_id: str | None = None
    query: str = ""
    original_answer: str = ""
    intent: str | None = None
    selected_tools: list[str] = Field(default_factory=list)
    called_tools: list[str] = Field(default_factory=list)
    hop_count: int = 0
    model: str = ""
    latency_ms: float = 0.0
    snapshot_found: bool = False
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=timezone.utc))


class CSATSummary(BaseModel):
    #//- thống kê chỉ số hài lòng csat tính trên tập feedback đã lọc
    total: int = 0
    up_count: int = 0
    down_count: int = 0
    with_correction_count: int = 0
    csat_score: float = 0.0


class FeedbackListResponse(BaseModel):
    #//- kết quả trả về cho api liệt kê feedback kèm csat và phân trang
    project_code: str
    tenant_id: str
    total: int
    limit: int
    offset: int
    csat: CSATSummary
    items: list[FeedbackRecord] = Field(default_factory=list)


class GoldenCaseDTO(BaseModel):
    #//- 1 dòng test case xuất ra json/jsonl tương thích trực tiếp với evals/
    id: str
    project_code: str
    tenant_id: str = DEFAULT_TENANT_ID
    query: str
    expected_intent: str | None = None
    expected_tools: list[str] = Field(default_factory=list)
    expected_agent: str | None = None
    expected_answer: str | None = None
    source_feedback_id: str | None = None
    trace_id: str | None = None
    rating: FeedbackRating | None = None
    reason: str | None = None
    tags: list[str] = Field(default_factory=list)


class TraceSnapshotStore(Protocol):
    #//- giao diện lưu và đọc trace snapshot theo phạm vi (project_code, tenant_id, trace_id)
    async def save_trace_snapshot(self, snapshot: TraceSnapshot) -> None: ...

    async def get_trace_snapshot(
        self,
        project_code: str,
        tenant_id: str,
        trace_id: str,
    ) -> TraceSnapshot | None: ...


class FeedbackStore(Protocol):
    #//- giao diện lưu trữ feedback, tính csat và xuất golden dataset
    async def create_feedback(self, req: FeedbackCreateRequest) -> FeedbackRecord: ...

    async def get_feedback(
        self,
        project_code: str,
        tenant_id: str,
        feedback_id: str,
    ) -> FeedbackRecord | None: ...

    async def list_feedback(
        self,
        project_code: str,
        tenant_id: str = DEFAULT_TENANT_ID,
        rating: FeedbackRating | None = None,
        has_correction: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> FeedbackListResponse: ...

    async def export_golden_dataset(
        self,
        project_code: str,
        tenant_id: str = DEFAULT_TENANT_ID,
        rating: FeedbackRating | None = None,
        only_with_correction: bool = False,
        limit: int = 1000,
    ) -> list[GoldenCaseDTO]: ...
