#//- định nghĩa các pydantic schema dto cho redis registry, sync api và chính sách rbac/guardrails
from typing import Any, Literal

from pydantic import BaseModel, Field

AccessLevel = Literal["PUBLIC", "INTERNAL", "ADMIN"]
ToolAccessLevel = Literal["read", "write", "destructive"]
ToolSource = Literal["builtin", "http", "mcp"]
ToolExecutionMode = Literal["local", "proxy", "direct"]


class AgentMetadata(BaseModel):
    #//- metadata cấu hình động của 1 agent lưu trong redis registry
    id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    description: str = ""
    tenant_id: str | None = None
    system_prompt: str = ""
    model: str | None = None
    access_level: AccessLevel = "INTERNAL"
    allowed_roles: list[str] = Field(default_factory=list)
    tool_ids: list[str] = Field(default_factory=list)
    rag_dataset_ids: list[str] = Field(default_factory=list)
    is_active: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class ToolMetadata(BaseModel):
    #//- metadata cấu hình động của 1 tool lưu trong redis registry
    id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    description: str = ""
    tenant_id: str | None = None
    input_schema: dict[str, Any] = Field(default_factory=dict)
    access_level: ToolAccessLevel = "read"
    allowed_roles: list[str] = Field(default_factory=list)
    source: ToolSource = "http"
    execution_mode: ToolExecutionMode = "proxy"
    endpoint: str | None = None
    method: str = "POST"
    timeout_seconds: float = 30.0
    requires_hitl: bool = False  #//- tách logic tool vào human-in-the-loop để xác nhận trước khi gửi dữ liệu tới tool
    is_active: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class RagDatasetMetadata(BaseModel):
    #//- metadata liên kết dataset tri thức rag theo tenant
    id: str = Field(..., min_length=1)
    name: str = ""
    tenant_id: str | None = None
    description: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class RolePolicy(BaseModel):
    #//- chính sách phân quyền rbac cấp project dùng cho cả 3 tầng
    admin_roles: list[str] = Field(default_factory=list)
    internal_roles: list[str] = Field(default_factory=list)
    role_agent_map: dict[str, list[str]] = Field(default_factory=dict)
    #//- ánh xạ tùy chọn role nghiệp vụ -> danh sách mức quyền tool (read/write/destructive)
    role_tool_access: dict[str, list[ToolAccessLevel]] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)


class GuardrailsPolicy(BaseModel):
    #//- chính sách guardrails động cấp project (sẽ áp dụng đầy đủ ở slice 9)
    injection_enabled: bool = True
    injection_threshold: float = Field(default=0.7, ge=0.0, le=1.0)
    pii_enabled: bool = True
    pii_types: list[str] = Field(default_factory=lambda: ["phone", "email", "cccd", "credit_card"])
    pii_ttl_seconds: int = Field(default=300, gt=0)
    output_unmask_mode: Literal["full", "partial", "keep_masked"] = "partial"
    block_secret_leak: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class SyncPayload(BaseModel):
    #//- payload đồng bộ metadata vào redis registry qua POST /api/agent/sync
    project_code: str = Field(..., min_length=1)
    tenant_id: str = "default"
    agent: AgentMetadata | None = None
    tool: ToolMetadata | None = None
    agents: list[AgentMetadata] = Field(default_factory=list)
    tools: list[ToolMetadata] = Field(default_factory=list)
    delete_agent_ids: list[str] = Field(default_factory=list)
    delete_tool_ids: list[str] = Field(default_factory=list)
    rag_datasets: list[RagDatasetMetadata] | None = None
    role_policy: RolePolicy | None = None
    guardrails_policy: GuardrailsPolicy | None = None


class SyncResult(BaseModel):
    #//- kết quả trả về sau khi đồng bộ metadata thành công
    project_code: str
    tenant_id: str
    upserted_agents: int = 0
    upserted_tools: int = 0
    deleted_agents: int = 0
    deleted_tools: int = 0
    updated_rag_datasets: int | None = None
    updated_role_policy: bool = False
    updated_guardrails_policy: bool = False


class EcosystemResponse(BaseModel):
    #//- dữ liệu hệ sinh thái agent/tool/dataset nhìn thấy được theo (project_code, tenant_id)
    project_code: str
    tenant_id: str
    agents: list[AgentMetadata]
    tools: list[ToolMetadata]
    rag_datasets: list[RagDatasetMetadata]
    role_policy: RolePolicy | None = None
    guardrails_policy: GuardrailsPolicy | None = None


class SyncStatusResponse(BaseModel):
    #//- trạng thái đồng bộ của 1 project trong redis
    project_code: str
    tenant_ids: list[str]
    agent_count: int
    tool_count: int
    rag_dataset_count: int
    has_role_policy: bool
    has_guardrails_policy: bool
    tenants: dict[str, dict[str, int]] | None = None
