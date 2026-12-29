#//- triển khai redis registry cô lập tuyệt đối theo project_code và tenant_id
from collections.abc import Iterable

from redis.asyncio import Redis

from app.core.enums import DEFAULT_TENANT_ID
from app.core.schemas import (
    AgentMetadata,
    EcosystemResponse,
    GuardrailsPolicy,
    RagDatasetMetadata,
    RolePolicy,
    SyncPayload,
    SyncResult,
    SyncStatusResponse,
    ToolMetadata,
)


def _normalize_project(project_code: str) -> str:
    #//- chuẩn hóa project_code và chặn giá trị rỗng để tránh lẫn keyspace
    cleaned = project_code.strip()
    if not cleaned:
        raise ValueError("project_code must not be empty")
    return cleaned


def _normalize_tenant(tenant_id: str | None) -> str:
    #//- chuẩn hóa tenant rỗng về default
    if not tenant_id:
        return DEFAULT_TENANT_ID
    cleaned = tenant_id.strip()
    return cleaned or DEFAULT_TENANT_ID


class RedisRegistry:
    #//- lớp lưu trữ metadata động trên redis, cấm rò rỉ chéo giữa project và giữa chi nhánh
    def __init__(self, redis_client: Redis, key_prefix: str = "agent_brain") -> None:
        self._redis = redis_client
        self._prefix = key_prefix.strip(":")

    def _project_root(self, project_code: str) -> str:
        #//- tiền tố gốc duy nhất cho từng project
        return f"{self._prefix}:{_normalize_project(project_code)}"

    def _agents_key(self, project_code: str, tenant_id: str) -> str:
        return f"{self._project_root(project_code)}:agents:{_normalize_tenant(tenant_id)}"

    def _tools_key(self, project_code: str, tenant_id: str) -> str:
        return f"{self._project_root(project_code)}:tools:{_normalize_tenant(tenant_id)}"

    def _rag_key(self, project_code: str, tenant_id: str) -> str:
        return f"{self._project_root(project_code)}:rag_datasets:{_normalize_tenant(tenant_id)}"

    def _tenants_key(self, project_code: str) -> str:
        return f"{self._project_root(project_code)}:tenants"

    def _role_policy_key(self, project_code: str) -> str:
        return f"{self._project_root(project_code)}:role_policy"

    def _guardrails_policy_key(self, project_code: str) -> str:
        return f"{self._project_root(project_code)}:guardrails_policy"

    def _visible_tenants(self, tenant_id: str) -> list[str]:
        #//- default chỉ thấy default; tenant cụ thể thấy default trước rồi overlay bằng chính nó
        normalized = _normalize_tenant(tenant_id)
        if normalized == DEFAULT_TENANT_ID:
            return [DEFAULT_TENANT_ID]
        return [DEFAULT_TENANT_ID, normalized]

    async def sync(self, payload: SyncPayload) -> SyncResult:
        #//- đồng bộ agent, tool, rag_datasets và policy vào đúng keyspace (project_code, tenant_id)
        project = _normalize_project(payload.project_code)
        default_tenant = _normalize_tenant(payload.tenant_id)
        result = SyncResult(project_code=project, tenant_id=default_tenant)
        touched_tenants: set[str] = set()

        agents_to_save: list[AgentMetadata] = list(payload.agents)
        if payload.agent is not None:
            agents_to_save.append(payload.agent)

        for agent in agents_to_save:
            target_tenant = _normalize_tenant(agent.tenant_id if agent.tenant_id is not None else default_tenant)
            item = agent.model_copy(update={"tenant_id": target_tenant})
            await self._redis.hset(self._agents_key(project, target_tenant), item.id, item.model_dump_json())
            touched_tenants.add(target_tenant)
            result.upserted_agents += 1

        tools_to_save: list[ToolMetadata] = list(payload.tools)
        if payload.tool is not None:
            tools_to_save.append(payload.tool)

        for tool in tools_to_save:
            target_tenant = _normalize_tenant(tool.tenant_id if tool.tenant_id is not None else default_tenant)
            item = tool.model_copy(update={"tenant_id": target_tenant})
            await self._redis.hset(self._tools_key(project, target_tenant), item.id, item.model_dump_json())
            touched_tenants.add(target_tenant)
            result.upserted_tools += 1

        if payload.delete_agent_ids:
            deleted = await self._redis.hdel(self._agents_key(project, default_tenant), *payload.delete_agent_ids)
            result.deleted_agents = int(deleted)

        if payload.delete_tool_ids:
            deleted = await self._redis.hdel(self._tools_key(project, default_tenant), *payload.delete_tool_ids)
            result.deleted_tools = int(deleted)

        if payload.rag_datasets is not None:
            key = self._rag_key(project, default_tenant)
            await self._redis.delete(key)
            for ds in payload.rag_datasets:
                item = ds.model_copy(update={"tenant_id": default_tenant})
                await self._redis.hset(key, item.id, item.model_dump_json())
            touched_tenants.add(default_tenant)
            result.updated_rag_datasets = len(payload.rag_datasets)

        if payload.role_policy is not None:
            await self.set_role_policy(project, payload.role_policy)
            result.updated_role_policy = True

        if payload.guardrails_policy is not None:
            await self.set_guardrails_policy(project, payload.guardrails_policy)
            result.updated_guardrails_policy = True

        if touched_tenants:
            await self._redis.sadd(self._tenants_key(project), *touched_tenants)

        return result

    async def list_agents(self, project_code: str, tenant_id: str = DEFAULT_TENANT_ID) -> list[AgentMetadata]:
        #//- gom agent theo thứ tự phân cấp tenant, không gom sang tenant khác
        merged: dict[str, AgentMetadata] = {}
        for tid in self._visible_tenants(tenant_id):
            raw_map = await self._redis.hgetall(self._agents_key(project_code, tid))
            for agent_id, raw_json in raw_map.items():
                merged[agent_id] = AgentMetadata.model_validate_json(raw_json)
        return sorted(merged.values(), key=lambda item: item.id)

    async def get_agent(
        self,
        project_code: str,
        agent_id: str,
        tenant_id: str = DEFAULT_TENANT_ID,
    ) -> AgentMetadata | None:
        #//- tìm agent ưu tiên bản riêng của tenant trước rồi mới tới default
        for tid in reversed(self._visible_tenants(tenant_id)):
            raw_json = await self._redis.hget(self._agents_key(project_code, tid), agent_id)
            if raw_json is not None:
                return AgentMetadata.model_validate_json(raw_json)
        return None

    async def list_tools(self, project_code: str, tenant_id: str = DEFAULT_TENANT_ID) -> list[ToolMetadata]:
        #//- gom tool theo thứ tự phân cấp tenant, không gom sang tenant khác
        merged: dict[str, ToolMetadata] = {}
        for tid in self._visible_tenants(tenant_id):
            raw_map = await self._redis.hgetall(self._tools_key(project_code, tid))
            for tool_id, raw_json in raw_map.items():
                merged[tool_id] = ToolMetadata.model_validate_json(raw_json)
        return sorted(merged.values(), key=lambda item: item.id)

    async def get_tool(
        self,
        project_code: str,
        tool_id: str,
        tenant_id: str = DEFAULT_TENANT_ID,
    ) -> ToolMetadata | None:
        #//- tìm tool ưu tiên bản riêng của tenant trước rồi mới tới default
        for tid in reversed(self._visible_tenants(tenant_id)):
            raw_json = await self._redis.hget(self._tools_key(project_code, tid), tool_id)
            if raw_json is not None:
                return ToolMetadata.model_validate_json(raw_json)
        return None

    async def list_rag_datasets(
        self,
        project_code: str,
        tenant_id: str = DEFAULT_TENANT_ID,
    ) -> list[RagDatasetMetadata]:
        #//- gom rag dataset theo thứ tự phân cấp tenant
        merged: dict[str, RagDatasetMetadata] = {}
        for tid in self._visible_tenants(tenant_id):
            raw_map = await self._redis.hgetall(self._rag_key(project_code, tid))
            for ds_id, raw_json in raw_map.items():
                merged[ds_id] = RagDatasetMetadata.model_validate_json(raw_json)
        return sorted(merged.values(), key=lambda item: item.id)

    async def replace_rag_dataset_id(
        self,
        project_code: str,
        tenant_id: str,
        old_id: str,
        new_id: str,
    ) -> bool:
        #//- cập nhật bền vững dataset id sau self-healing ngay trên đúng tenant chứa bản ghi cũ
        if not old_id or not new_id or old_id == new_id:
            return False
        for tid in reversed(self._visible_tenants(tenant_id)):
            key = self._rag_key(project_code, tid)
            raw_json = await self._redis.hget(key, old_id)
            if raw_json is not None:
                ds = RagDatasetMetadata.model_validate_json(raw_json)
                updated = ds.model_copy(update={"id": new_id})
                await self._redis.hdel(key, old_id)
                await self._redis.hset(key, new_id, updated.model_dump_json())
                return True
        return False

    async def get_role_policy(self, project_code: str) -> RolePolicy | None:
        #//- đọc chính sách rbac riêng của project, không fallback chéo project khác
        raw_json = await self._redis.get(self._role_policy_key(project_code))
        if raw_json is None:
            return None
        return RolePolicy.model_validate_json(raw_json)

    async def set_role_policy(self, project_code: str, policy: RolePolicy) -> RolePolicy:
        await self._redis.set(self._role_policy_key(project_code), policy.model_dump_json())
        return policy

    async def delete_role_policy(self, project_code: str) -> bool:
        deleted = await self._redis.delete(self._role_policy_key(project_code))
        return bool(deleted)

    async def get_guardrails_policy(self, project_code: str) -> GuardrailsPolicy | None:
        #//- đọc chính sách guardrails riêng của project, không fallback chéo project khác
        raw_json = await self._redis.get(self._guardrails_policy_key(project_code))
        if raw_json is None:
            return None
        return GuardrailsPolicy.model_validate_json(raw_json)

    async def set_guardrails_policy(
        self,
        project_code: str,
        policy: GuardrailsPolicy,
    ) -> GuardrailsPolicy:
        await self._redis.set(self._guardrails_policy_key(project_code), policy.model_dump_json())
        return policy

    async def delete_guardrails_policy(self, project_code: str) -> bool:
        deleted = await self._redis.delete(self._guardrails_policy_key(project_code))
        return bool(deleted)

    async def get_ecosystem(
        self,
        project_code: str,
        tenant_id: str = DEFAULT_TENANT_ID,
    ) -> EcosystemResponse:
        #//- trả về toàn cảnh tài nguyên nhìn thấy được của 1 cặp (project_code, tenant_id)
        project = _normalize_project(project_code)
        tenant = _normalize_tenant(tenant_id)
        return EcosystemResponse(
            project_code=project,
            tenant_id=tenant,
            agents=await self.list_agents(project, tenant),
            tools=await self.list_tools(project, tenant),
            rag_datasets=await self.list_rag_datasets(project, tenant),
            role_policy=await self.get_role_policy(project),
            guardrails_policy=await self.get_guardrails_policy(project),
        )

    async def get_sync_status(self, project_code: str, full: bool = False) -> SyncStatusResponse:
        #//- thống kê số lượng metadata đã đồng bộ của 1 project trong redis
        project = _normalize_project(project_code)
        tenant_ids = sorted(await self._redis.smembers(self._tenants_key(project)))
        total_agents = 0
        total_tools = 0
        total_rag = 0
        detail: dict[str, dict[str, int]] = {}

        for tid in tenant_ids:
            a_count = int(await self._redis.hlen(self._agents_key(project, tid)))
            t_count = int(await self._redis.hlen(self._tools_key(project, tid)))
            r_count = int(await self._redis.hlen(self._rag_key(project, tid)))
            total_agents += a_count
            total_tools += t_count
            total_rag += r_count
            if full:
                detail[tid] = {
                    "agents": a_count,
                    "tools": t_count,
                    "rag_datasets": r_count,
                }

        return SyncStatusResponse(
            project_code=project,
            tenant_ids=tenant_ids,
            agent_count=total_agents,
            tool_count=total_tools,
            rag_dataset_count=total_rag,
            has_role_policy=bool(await self._redis.exists(self._role_policy_key(project))),
            has_guardrails_policy=bool(await self._redis.exists(self._guardrails_policy_key(project))),
            tenants=detail if full else None,
        )

    async def delete_project_keys(self, project_code: str, extra_keys: Iterable[str] = ()) -> int:
        #//- tiện ích dọn sạch toàn bộ key của 1 project (dùng cho test tích hợp hoặc bảo trì)
        pattern = f"{self._project_root(project_code)}:*"
        keys = [key async for key in self._redis.scan_iter(match=pattern)]
        keys.extend(extra_keys)
        if not keys:
            return 0
        return int(await self._redis.delete(*keys))
