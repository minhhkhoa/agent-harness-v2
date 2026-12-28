#//- lưu trữ trace cơ bản dạng in-memory ring buffer và chuẩn hóa thông tin bước thực thi
from collections import deque
from datetime import datetime, timezone
from threading import Lock
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.enums import DEFAULT_TENANT_ID
from app.core.schemas import ToolMetadata

StepStatus = Literal["started", "completed", "error", "blocked"]


class TraceStep(BaseModel):
    #//- thông tin 1 bước xử lý trong lượt chạy agent
    name: str
    display_name: str = ""
    description: str = ""
    status: StepStatus = "completed"
    latency_ms: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class TraceRecord(BaseModel):
    #//- bản ghi trace cơ bản của 1 lượt chạy end-to-end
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
    reply_preview: str = ""
    model: str = ""
    tier_name: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    llm_calls: int = 0
    handoff_count: int = 0
    tool_calls_count: int = 0
    has_warning: bool = False
    latency_ms: float = 0.0
    error: str | None = None
    steps: list[TraceStep] = Field(default_factory=list)
    llm_calls_detail: list[dict[str, Any]] = Field(default_factory=list)
    agent_inventory: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=timezone.utc))


def format_step_info(
    step_name: str,
    tools_by_id: dict[str, ToolMetadata] | None = None,
    fallback_description: str = "",
) -> tuple[str, str]:
    #//- lấy tên và mô tả thân thiện từ metadata tool trong redis, nếu không có thì dùng fallback sạch
    cleaned_name = (step_name or "").strip()
    if tools_by_id and cleaned_name in tools_by_id:
        tool = tools_by_id[cleaned_name]
        display = tool.name.strip() if tool.name else cleaned_name
        desc = tool.description.strip() if tool.description else fallback_description
        return display, desc

    #//- hỗ trợ tên step mặc định của runtime bằng cách chuyển snake_case sang nhãn dễ đọc
    default_labels: dict[str, tuple[str, str]] = {
        "resolve_agent": ("Chọn agent & kiểm tra quyền", "Tra cứu metadata agent trong Redis và áp RBAC 3 tầng."),
        "intent_routing": ("Phân loại intent & lọc tool", "Chạy RBAC tầng tool rồi phân loại intent 3 tầng (Regex + BM25 + Vocab) để chọn tập tool gọn."),
        "build_prompt": ("Xây dựng system prompt", "Render template Jinja2 theo kênh và múi giờ cấu hình động."),
        "llm_invoke": ("Gọi LLM (sync)", "Gọi LLMGateway 3 tầng fallback và lọc nội dung suy luận."),
        "llm_stream": ("Gọi LLM (stream)", "Stream SSE qua RedactedThinkingBuffer theo thời gian thực."),
    }
    if cleaned_name in default_labels:
        return default_labels[cleaned_name]

    readable = cleaned_name.replace("_", " ").strip().capitalize() or "Step"
    return readable, fallback_description


class InMemoryTraceStore:
    #//- bộ lưu trace tạm trên bộ nhớ dạng ring buffer phục vụ /logs ở đợt 2c (nâng cấp redis snapshot ở slice 6)
    def __init__(self, max_records: int = 500) -> None:
        self._max_records = max(1, max_records)
        self._records: deque[TraceRecord] = deque(maxlen=self._max_records)
        self._lock = Lock()

    def add(self, record: TraceRecord) -> None:
        #//- thêm 1 bản ghi trace mới, tự đẩy bản cũ nhất ra khi chạm giới hạn
        with self._lock:
            self._records.append(record)

    def get_by_trace_id(self, trace_id: str) -> TraceRecord | None:
        #//- tìm trace theo trace_id (quét ngược để ưu tiên bản ghi mới nhất)
        with self._lock:
            for item in reversed(self._records):
                if item.trace_id == trace_id:
                    return item
        return None

    def list_recent(
        self,
        limit: int = 50,
        project_code: str | None = None,
        tenant_id: str | None = None,
        session_id: str | None = None,
        search: str | None = None,
        only_warnings: bool = False,
    ) -> list[TraceRecord]:
        #//- liệt kê các trace gần nhất, hỗ trợ lọc theo project, tenant, session, từ khóa và cảnh báo
        bounded = max(1, min(limit, self._max_records))
        sid_filter = session_id.strip().lower() if session_id and session_id.strip() else None
        q = search.strip().lower() if search and search.strip() else None
        with self._lock:
            items = list(reversed(self._records))
        filtered: list[TraceRecord] = []
        for item in items:
            if project_code and project_code != "all" and item.project_code != project_code:
                continue
            if tenant_id and tenant_id != "all" and item.tenant_id != tenant_id:
                continue
            if sid_filter and item.session_id.strip().lower() != sid_filter:
                continue
            if only_warnings and not (item.has_warning or item.status != "completed" or item.error):
                continue
            if q:
                hay = f"{item.trace_id} {item.session_id} {item.agent_id or ''} {item.user_message} {item.reply_preview} {item.mode}".lower()
                if q not in hay:
                    continue
            filtered.append(item)
            if len(filtered) >= bounded:
                break
        return filtered

    def clear(self) -> None:
        #//- xóa toàn bộ trace trong bộ nhớ (tiện cho unit test)
        with self._lock:
            self._records.clear()
