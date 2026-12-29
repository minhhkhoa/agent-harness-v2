#//- khai báo các api quản trị redis registry, ecosystem và crud policy theo API_CONTRACTS.md
from fastapi import APIRouter, Depends, Query, Request

from app.core.enums import DEFAULT_TENANT_ID
from app.core.errors import ConfigError, NotFoundError
from app.core.registry import RedisRegistry
from app.core.schemas import (
    AgentMetadata,
    EcosystemResponse,
    GuardrailsPolicy,
    RolePolicy,
    SyncPayload,
    SyncResult,
    SyncStatusResponse,
    ToolMetadata,
)
from app.core.security import verify_client_api_key
from app.tools.builtin.executor import get_builtin_tool_contracts

router = APIRouter(
    prefix="/api/agent",
    tags=["registry"],
    dependencies=[Depends(verify_client_api_key)],
)


def get_registry(request: Request) -> RedisRegistry:
    #//- lấy redis registry từ app.state, fail-fast nếu chưa khởi tạo redis
    registry: RedisRegistry | None = getattr(request.app.state, "registry", None)
    if registry is None:
        raise ConfigError("redis registry is not configured; check REDIS_URL")
    return registry


@router.post("/sync", response_model=SyncResult)
async def sync_metadata(
    payload: SyncPayload,
    request: Request,
    registry: RedisRegistry = Depends(get_registry),
) -> SyncResult:
    #//- đồng bộ agent, tool, rag_datasets và policy vào redis; xóa rag cache khi danh sách dataset thay đổi
    result = await registry.sync(payload)
    if payload.rag_datasets is not None:
        rag_cache = getattr(request.app.state, "rag_cache", None)
        if rag_cache is not None:
            await rag_cache.invalidate_tenant(payload.project_code, payload.tenant_id)
    return result


@router.get("/ecosystem", response_model=EcosystemResponse)
async def get_ecosystem(
    project_code: str = Query(..., min_length=1),
    tenant_id: str = Query(default=DEFAULT_TENANT_ID),
    registry: RedisRegistry = Depends(get_registry),
) -> EcosystemResponse:
    #//- trả về hệ sinh thái tài nguyên theo đúng cặp (project_code, tenant_id)
    return await registry.get_ecosystem(project_code=project_code, tenant_id=tenant_id)


@router.get("/builtins", response_model=list[ToolMetadata])
async def list_builtin_tools() -> list[ToolMetadata]:
    #//- trả danh sách tool built-in mặc định của hệ thống từ một nguồn chân lý duy nhất
    return [
        ToolMetadata(
            id=c.name,
            name=c.name,
            description=c.description,
            tenant_id="*",
            input_schema=c.input_schema,
            access_level=c.access_level,
            allowed_roles=c.allowed_roles,
            source=c.source,
            execution_mode=c.execution_mode,
            timeout_seconds=c.timeout_seconds,
            requires_hitl=c.requires_hitl,
            is_active=c.is_active,
            metadata=c.metadata,
        )
        for c in get_builtin_tool_contracts()
    ]


@router.get("/sync/status", response_model=SyncStatusResponse)
async def get_sync_status(
    project_code: str = Query(..., min_length=1),
    full: bool = Query(default=False),
    registry: RedisRegistry = Depends(get_registry),
) -> SyncStatusResponse:
    #//- xem trạng thái đồng bộ của project trong redis
    return await registry.get_sync_status(project_code=project_code, full=full)


@router.get("/agents/{agent_id}", response_model=AgentMetadata)
async def get_agent(
    agent_id: str,
    project_code: str = Query(..., min_length=1),
    tenant_id: str = Query(default=DEFAULT_TENANT_ID),
    registry: RedisRegistry = Depends(get_registry),
) -> AgentMetadata:
    #//- lấy chi tiết 1 agent trong phạm vi (project_code, tenant_id)
    agent = await registry.get_agent(project_code=project_code, agent_id=agent_id, tenant_id=tenant_id)
    if agent is None:
        raise NotFoundError(f"agent '{agent_id}' not found")
    return agent


@router.get("/tools/{tool_id}", response_model=ToolMetadata)
async def get_tool(
    tool_id: str,
    project_code: str = Query(..., min_length=1),
    tenant_id: str = Query(default=DEFAULT_TENANT_ID),
    registry: RedisRegistry = Depends(get_registry),
) -> ToolMetadata:
    #//- lấy chi tiết 1 tool trong phạm vi (project_code, tenant_id)
    tool = await registry.get_tool(project_code=project_code, tool_id=tool_id, tenant_id=tenant_id)
    if tool is None:
        raise NotFoundError(f"tool '{tool_id}' not found")
    return tool


@router.get("/role-policy/{project_code}", response_model=RolePolicy)
async def get_role_policy(
    project_code: str,
    registry: RedisRegistry = Depends(get_registry),
) -> RolePolicy:
    #//- lấy chính sách rbac riêng của project, trả 404 nếu chưa cấu hình
    policy = await registry.get_role_policy(project_code)
    if policy is None:
        raise NotFoundError(f"role_policy for project '{project_code}' not found")
    return policy


@router.put("/role-policy/{project_code}", response_model=RolePolicy)
async def put_role_policy(
    project_code: str,
    policy: RolePolicy,
    registry: RedisRegistry = Depends(get_registry),
) -> RolePolicy:
    #//- tạo mới hoặc cập nhật chính sách rbac của project
    return await registry.set_role_policy(project_code, policy)


@router.delete("/role-policy/{project_code}")
async def delete_role_policy(
    project_code: str,
    registry: RedisRegistry = Depends(get_registry),
) -> dict[str, bool]:
    #//- xóa chính sách rbac của project
    deleted = await registry.delete_role_policy(project_code)
    return {"deleted": deleted}


@router.get("/guardrails-policy/{project_code}", response_model=GuardrailsPolicy)
async def get_guardrails_policy(
    project_code: str,
    registry: RedisRegistry = Depends(get_registry),
) -> GuardrailsPolicy:
    #//- lấy chính sách guardrails riêng của project, trả 404 nếu chưa cấu hình
    policy = await registry.get_guardrails_policy(project_code)
    if policy is None:
        raise NotFoundError(f"guardrails_policy for project '{project_code}' not found")
    return policy


@router.put("/guardrails-policy/{project_code}", response_model=GuardrailsPolicy)
async def put_guardrails_policy(
    project_code: str,
    policy: GuardrailsPolicy,
    registry: RedisRegistry = Depends(get_registry),
) -> GuardrailsPolicy:
    #//- tạo mới hoặc cập nhật chính sách guardrails của project
    return await registry.set_guardrails_policy(project_code, policy)


@router.delete("/guardrails-policy/{project_code}")
async def delete_guardrails_policy(
    project_code: str,
    registry: RedisRegistry = Depends(get_registry),
) -> dict[str, bool]:
    #//- xóa chính sách guardrails của project
    deleted = await registry.delete_guardrails_policy(project_code)
    return {"deleted": deleted}
