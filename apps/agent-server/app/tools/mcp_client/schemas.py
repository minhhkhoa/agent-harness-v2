#//- định nghĩa schema cấu hình kết nối mcp server gắn chặt phạm vi project và tenant
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.enums import DEFAULT_TENANT_ID, ToolAccessLevel

MCPTransport = Literal["stdio", "sse", "streamable_http"]


class MCPServerConfig(BaseModel):
    #//- cấu hình 1 mcp server; với transport stdio chỉ nạp từ nguồn quản trị tin cậy,
    #//- tuyệt đối cấm end-user truyền command/args tùy ý
    server_id: str = Field(..., min_length=1, description="mã định danh duy nhất của mcp server")
    project_code: str = Field(..., min_length=1, description="mã dự án sở hữu kết nối mcp")
    tenant_id: str = Field(default=DEFAULT_TENANT_ID, description="mã tenant sở hữu kết nối mcp")
    transport: MCPTransport = Field(default="streamable_http", description="giao thức kết nối mcp")
    #//- cấu hình cho transport stdio (chỉ admin cấu hình)
    command: str | None = Field(default=None, description="lệnh thực thi cho transport stdio")
    args: list[str] = Field(default_factory=list, description="tham số lệnh cho transport stdio")
    env: dict[str, str] | None = Field(default=None, description="biến môi trường tùy chọn cho subprocess stdio")
    #//- cấu hình cho transport sse / streamable_http
    url: str | None = Field(default=None, description="url endpoint của mcp server")
    headers: dict[str, str] = Field(default_factory=dict, description="header bổ sung cho sse/streamable_http")
    #//- kiểm soát đặt tên và phân quyền mặc định
    tool_name_prefix: str | None = Field(
        default=None,
        description="tiền tố đặt trước tên tool để tránh đè nhau khi gắn nhiều mcp server (vd: crm__)",
    )
    default_access_level: ToolAccessLevel = Field(
        default=ToolAccessLevel.WRITE,
        description="mức quyền fallback khi mcp tool không khai báo annotations (không mặc định read mù quáng)",
    )
    timeout_seconds: float = Field(default=30.0, gt=0)

    @field_validator("project_code", "server_id", mode="before")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        #//- loại bỏ khoảng trắng thừa và chặn giá trị rỗng
        cleaned = value.strip() if isinstance(value, str) else value
        if not cleaned:
            raise ValueError("server_id and project_code must not be empty")
        return cleaned

    @field_validator("tenant_id", mode="before")
    @classmethod
    def _normalize_tenant(cls, value: str | None) -> str:
        #//- chuẩn hóa tenant rỗng về default
        if value is None:
            return DEFAULT_TENANT_ID
        cleaned = value.strip() if isinstance(value, str) else str(value).strip()
        return cleaned or DEFAULT_TENANT_ID

    @model_validator(mode="after")
    def _validate_transport_fields(self) -> "MCPServerConfig":
        #//- kiểm tra đủ trường bắt buộc tương ứng từng transport
        if self.transport == "stdio":
            if not (self.command or "").strip():
                raise ValueError("transport 'stdio' yêu cầu trường command")
        else:
            if not (self.url or "").strip():
                raise ValueError(f"transport '{self.transport}' yêu cầu trường url")
        return self

    @property
    def session_key(self) -> tuple[str, str, str]:
        #//- khóa cô lập session mcp bắt buộc theo (project_code, tenant_id, server_id)
        return (self.project_code, self.tenant_id, self.server_id)

    def resolve_local_tool_name(self, remote_name: str) -> str:
        #//- gắn tiền tố nếu có cấu hình để tránh ghi đè tên giữa nhiều mcp server
        prefix = (self.tool_name_prefix or "").strip()
        if not prefix:
            return remote_name
        return f"{prefix}{remote_name}"
