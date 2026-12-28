#//- định nghĩa contract chuẩn cho mọi tool (builtin, http, mcp) và giao diện executor
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from app.core.context import ExecutionContext
from app.core.enums import DEFAULT_TENANT_ID, ToolAccessLevel, ToolExecutionMode, ToolSource
from app.core.schemas import ToolMetadata

ToolErrorKind = Literal[
    "none",
    "validation_error",
    "not_found",
    "forbidden_permission",
    "forbidden_policy",
    "rate_limited",
    "circuit_open",
    "timeout",
    "upstream_error",
    "ssrf_blocked",
    "execution_error",
]


class ToolContract(BaseModel):
    #//- hợp đồng thống nhất mô tả 1 tool từ mọi nguồn (builtin, http, mcp)
    name: str = Field(..., min_length=1, description="tên tool dùng cho llm gọi")
    description: str = Field(default="", description="mô tả ngắn gọn chức năng tool")
    input_schema: dict[str, Any] = Field(
        default_factory=lambda: {"type": "object", "properties": {}},
        description="json schema đầu vào của tool",
    )
    access_level: ToolAccessLevel = ToolAccessLevel.READ
    allowed_roles: list[str] = Field(
        default_factory=list,
        description="danh sách role được phép dùng riêng tool này (nếu có sẽ ưu tiên hơn access_level)",
    )
    source: ToolSource = ToolSource.BUILTIN
    execution_mode: ToolExecutionMode = ToolExecutionMode.LOCAL
    timeout_seconds: float = Field(default=30.0, gt=0)
    requires_hitl: bool = False
    #//- thông tin định danh & phạm vi cô lập (phục vụ registry, circuit breaker, mcp)
    tool_id: str | None = Field(default=None, description="id duy nhất của tool (mặc định dùng name)")
    project_code: str | None = Field(default=None, description="mã dự án sở hữu tool (none nếu là builtin dùng chung)")
    tenant_id: str | None = Field(default=None, description="mã tenant sở hữu tool (none hoặc default là dùng chung)")
    #//- thông tin kết nối cho http/mcp executor
    endpoint: str | None = None
    method: str = "POST"
    is_active: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def resolved_id(self) -> str:
        #//- trả về định danh ổn định ưu tiên tool_id nếu có
        return self.tool_id or self.name

    @property
    def normalized_tenant_id(self) -> str:
        #//- chuẩn hóa tenant rỗng về default để thống nhất quy tắc cô lập
        if self.tenant_id is None:
            return DEFAULT_TENANT_ID
        cleaned = self.tenant_id.strip()
        return cleaned or DEFAULT_TENANT_ID

    @classmethod
    def from_metadata(cls, meta: ToolMetadata, project_code: str | None = None) -> "ToolContract":
        #//- chuyển đổi tool metadata từ redis registry sang tool contract chuẩn
        return cls(
            tool_id=meta.id,
            name=meta.name,
            description=meta.description,
            input_schema=meta.input_schema or {"type": "object", "properties": {}},
            access_level=meta.access_level,
            allowed_roles=list(meta.allowed_roles),
            source=meta.source,
            execution_mode=meta.execution_mode,
            timeout_seconds=meta.timeout_seconds,
            requires_hitl=meta.requires_hitl or meta.access_level == ToolAccessLevel.DESTRUCTIVE,
            project_code=project_code,
            tenant_id=meta.tenant_id or DEFAULT_TENANT_ID,
            endpoint=meta.endpoint,
            method=meta.method,
            is_active=meta.is_active,
            metadata=meta.metadata,
        )


class ToolResult(BaseModel):
    #//- kết quả chuẩn hóa trả về từ mọi tool executor
    ok: bool
    tool_name: str
    output: Any = None
    error: str | None = None
    error_kind: ToolErrorKind = "none"
    status_code: int | None = None
    latency_ms: float | None = None
    tool_call_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ToolExecutor(Protocol):
    #//- giao diện chuẩn cho từng loại executor (builtin, http, mcp)
    async def execute(
        self,
        contract: ToolContract,
        args: dict[str, Any],
        ctx: ExecutionContext,
        tool_call_id: str | None = None,
    ) -> ToolResult: ...
