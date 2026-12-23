#//- định nghĩa protocol LLMGateway và các dto phản hồi chuẩn cho tầng llm
from collections.abc import AsyncIterator
from typing import Any, Protocol

from pydantic import BaseModel, Field

from app.core.context import ExecutionContext


class LLMProviderConfig(BaseModel):
    #//- cấu hình 1 tier llm đọc từ biến môi trường, không hardcode provider
    name: str
    base_url: str | None = None
    api_key: str
    model: str
    timeout_seconds: float = 30.0
    disable_thinking: bool = False


class ToolCallRecord(BaseModel):
    #//- bản ghi chuẩn hóa của 1 lời gọi tool từ llm hoặc text recovery
    id: str = ""
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    recovered: bool = False


class LLMResponse(BaseModel):
    #//- kết quả phản hồi đồng bộ từ LLMGateway
    content: str = ""
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    model: str = ""
    tier_name: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0


class LLMChunk(BaseModel):
    #//- mảnh phản hồi stream từ LLMGateway
    delta: str = ""
    tier_name: str = ""
    model: str = ""
    done: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0


class LLMGateway(Protocol):
    #//- giao diện chuẩn cho mọi cài đặt llm gateway
    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse: ...

    def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]: ...
