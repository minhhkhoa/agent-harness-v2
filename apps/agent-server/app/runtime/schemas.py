#//- định nghĩa các pydantic dto chuẩn cho execution pipeline, sse stream và openai-compatible api
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from app.core.enums import DEFAULT_TENANT_ID
from app.observability.trace import TraceStep

MessageRole = Literal["system", "user", "assistant", "tool"]


class ChatMessage(BaseModel):
    #//- tin nhắn chuẩn hóa đi vào execution pipeline
    role: MessageRole = "user"
    content: str = ""
    name: str | None = None


class UsageSummaryDTO(BaseModel):
    #//- tóm tắt token của lượt chạy (kèm cached_tokens và model_breakdown)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    llm_calls: int = 1
    model_breakdown: dict[str, int] = Field(default_factory=dict)


class ChatRequest(BaseModel):
    #//- payload đầu vào dùng chung cho POST /api/agent/chat và POST /api/agent/stream
    project_code: str = Field(..., min_length=1)
    tenant_id: str = DEFAULT_TENANT_ID
    agent_id: str | None = None
    session_id: str = Field(default_factory=lambda: uuid4().hex)
    user_id: str | None = None
    staff_id: str | None = None
    role_code: str | None = None
    is_staff: bool = False
    allowed_agent_ids: list[str] | None = None
    channel: str = "api"
    timezone: str | None = None
    message: str = Field(..., min_length=1)
    history: list[ChatMessage] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ChatResponse(BaseModel):
    #//- kết quả phản hồi đồng bộ từ execution pipeline
    reply: str
    trace_id: str
    session_id: str
    project_code: str
    tenant_id: str
    agent_id: str
    model: str = ""
    tier_name: str = ""
    usage: UsageSummaryDTO = Field(default_factory=UsageSummaryDTO)
    steps: list[TraceStep] = Field(default_factory=list)


class StreamEvent(BaseModel):
    #//- sự kiện sse phát ra từ POST /api/agent/stream
    event: Literal["meta", "delta", "done", "error"]
    data: dict[str, Any] = Field(default_factory=dict)


class OpenAIMessage(BaseModel):
    #//- tin nhắn đầu vào theo chuẩn OpenAI Chat Completions API
    role: MessageRole
    content: str | list[dict[str, Any]] = ""
    name: str | None = None

    def extract_text(self) -> str:
        #//- trích xuất phần text thuần kể cả khi client gửi content dạng mảng blocks
        if isinstance(self.content, str):
            return self.content
        parts: list[str] = []
        for item in self.content:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)


class OpenAIChatCompletionRequest(BaseModel):
    #//- request chuẩn OpenAI kèm các trường ngữ cảnh mở rộng tùy chọn
    model: str | None = None
    messages: list[OpenAIMessage] = Field(..., min_length=1)
    stream: bool = False
    user: str | None = None
    project_code: str | None = None
    tenant_id: str | None = None
    session_id: str | None = None
    role_code: str | None = None
    is_staff: bool = False
    allowed_agent_ids: list[str] | None = None
    channel: str = "api"


class OpenAIModelItem(BaseModel):
    #//- mô tả 1 model/agent theo chuẩn GET /v1/models
    id: str
    object: Literal["model"] = "model"
    created: int = 0
    owned_by: str = "agent-harness-v2"


class OpenAIModelListResponse(BaseModel):
    #//- danh sách model trả về từ GET /v1/models
    object: Literal["list"] = "list"
    data: list[OpenAIModelItem] = Field(default_factory=list)
