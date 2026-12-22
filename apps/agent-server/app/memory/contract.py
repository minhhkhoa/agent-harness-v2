#//- định nghĩa contract bộ nhớ ngắn hạn (và mở rộng dài hạn ở slice 10)
from datetime import datetime, timezone
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from app.core.context import ExecutionContext

MemoryRole = Literal["system", "user", "assistant", "tool"]


def utc_now_iso() -> str:
    #//- trả về mốc thời gian utc chuẩn iso-8601
    return datetime.now(timezone.utc).isoformat()


class MemoryMessage(BaseModel):
    #//- tin nhắn lưu trữ trong checkpoint hội thoại ngắn hạn
    role: MemoryRole
    content: str = ""
    name: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class MemoryCheckpointState(BaseModel):
    #//- trạng thái checkpoint đầy đủ của 1 phiên (project_code, tenant_id, session_id)
    messages: list[MemoryMessage] = Field(default_factory=list)
    summary: str | None = None
    updated_at: str = Field(default_factory=utc_now_iso)


class MemoryWindow(BaseModel):
    #//- cửa sổ ngữ cảnh đã cắt theo sliding window để nạp vào llm
    messages: list[MemoryMessage] = Field(default_factory=list)
    summary: str | None = None
    total_messages: int = 0


class MemoryProvider(Protocol):
    #//- giao diện chuẩn cho bộ nhớ ngắn hạn (chừa chỗ mở rộng long-term ở slice 10)
    async def has_history(self, ctx: ExecutionContext) -> bool: ...

    async def load_window(self, ctx: ExecutionContext) -> MemoryWindow: ...

    async def save_checkpoint(self, ctx: ExecutionContext, state: MemoryCheckpointState) -> None: ...

    async def append_messages(
        self,
        ctx: ExecutionContext,
        messages: list[MemoryMessage],
    ) -> MemoryCheckpointState: ...

    async def summarize_if_needed(self, ctx: ExecutionContext) -> bool: ...
