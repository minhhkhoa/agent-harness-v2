#//- định nghĩa contract bộ nhớ ngắn hạn (và mở rộng dài hạn ở slice 10)
import hashlib
from datetime import datetime, timezone
from typing import Any, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from app.core.context import ExecutionContext

MemoryRole = Literal["system", "user", "assistant", "tool"]


def utc_now_iso() -> str:
    #//- trả về mốc thời gian utc chuẩn iso-8601
    return datetime.now(timezone.utc).isoformat()


class MemoryMessage(BaseModel):
    #//- tin nhắn lưu trữ trong checkpoint hội thoại ngắn hạn (có id ổn định, tương thích ngược checkpoint cũ)
    id: str = Field(default_factory=lambda: uuid4().hex)
    role: MemoryRole
    content: str = ""
    name: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class MemoryCheckpointState(BaseModel):
    #//- trạng thái checkpoint đầy đủ của 1 phiên (project_code, tenant_id, session_id)
    messages: list[MemoryMessage] = Field(default_factory=list)
    summary: str | None = None
    updated_at: str = Field(default_factory=utc_now_iso)

    @model_validator(mode="before")
    @classmethod
    def _assign_deterministic_legacy_ids(cls, data: Any) -> Any:
        #//- gán id tất định cho tin nhắn từ checkpoint json cũ chưa có trường id để summarizer khớp chính xác
        if not isinstance(data, dict):
            return data
        raw_messages = data.get("messages")
        if not isinstance(raw_messages, list):
            return data
        patched: list[Any] = []
        changed = False
        for idx, item in enumerate(raw_messages):
            if isinstance(item, dict) and not item.get("id"):
                raw_key = (
                    f"{idx}|{item.get('role', '')}|{item.get('name', '')}|"
                    f"{item.get('created_at', '')}|{item.get('content', '')}"
                )
                legacy_id = f"legacy_{hashlib.sha256(raw_key.encode('utf-8')).hexdigest()[:24]}"
                patched.append({**item, "id": legacy_id})
                changed = True
            else:
                patched.append(item)
        if not changed:
            return data
        return {**data, "messages": patched}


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
