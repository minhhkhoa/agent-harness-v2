#//- khung tool registry quản lý đăng ký, cô lập tenant và điều phối thực thi tool
from typing import Any

from app.core.context import ExecutionContext
from app.core.enums import DEFAULT_TENANT_ID
from app.core.schemas import ToolSource
from app.tools.contract import ToolContract, ToolExecutor, ToolResult


class ToolRegistry:
    #//- sổ đăng ký trung tâm cho toàn bộ tool (builtin, http, mcp) theo project và tenant
    def __init__(self) -> None:
        #//- lưu executor ứng với từng nguồn tool (builtin/http/mcp)
        self._executors: dict[ToolSource, ToolExecutor] = {}
        #//- lưu tool contract theo khóa (project_code, tenant_id, tool_name); builtin dùng project_code="*"
        self._tools: dict[tuple[str, str, str], ToolContract] = {}

    def register_executor(self, source: ToolSource, executor: ToolExecutor) -> None:
        #//- gắn executor xử lý cho 1 nguồn tool cụ thể
        self._executors[source] = executor

    def register_tool(self, contract: ToolContract) -> None:
        #//- đăng ký 1 tool contract vào registry với phạm vi project/tenant rõ ràng
        project_key = (contract.project_code or "*").strip() or "*"
        tenant_key = contract.normalized_tenant_id
        self._tools[(project_key, tenant_key, contract.name)] = contract

    def unregister_tool(
        self,
        name: str,
        project_code: str | None = None,
        tenant_id: str | None = None,
    ) -> bool:
        #//- gỡ bỏ tool khỏi registry theo đúng khóa cô lập
        project_key = (project_code or "*").strip() or "*"
        tenant_key = (tenant_id or DEFAULT_TENANT_ID).strip() or DEFAULT_TENANT_ID
        return self._tools.pop((project_key, tenant_key, name), None) is not None

    def get_tool(self, name: str, ctx: ExecutionContext) -> ToolContract | None:
        #//- ưu tiên tool riêng của tenant, sau đó mới rơi về default cùng project và cuối cùng là builtin chung
        candidates = (
            (ctx.project_code, ctx.tenant_id, name),
            (ctx.project_code, DEFAULT_TENANT_ID, name),
            ("*", DEFAULT_TENANT_ID, name),
        )
        for key in candidates:
            contract = self._tools.get(key)
            if contract is not None and contract.is_active:
                return contract
        return None

    def list_tools(self, ctx: ExecutionContext) -> list[ToolContract]:
        #//- liệt kê tool hợp lệ cho (project_code, tenant_id) mà không rò rỉ chéo tenant hoặc project
        resolved: dict[str, ToolContract] = {}
        #//- nạp từ ưu tiên thấp đến cao để tool của tenant hiện tại ghi đè default cùng tên
        ordered_scopes = [("*", DEFAULT_TENANT_ID), (ctx.project_code, DEFAULT_TENANT_ID)]
        if ctx.tenant_id != DEFAULT_TENANT_ID:
            ordered_scopes.append((ctx.project_code, ctx.tenant_id))

        for scope_project, scope_tenant in ordered_scopes:
            for (proj, tenant, name), contract in self._tools.items():
                if proj == scope_project and tenant == scope_tenant and contract.is_active:
                    resolved[name] = contract
        return list(resolved.values())

    async def execute(
        self,
        name: str,
        args: dict[str, Any],
        ctx: ExecutionContext,
        tool_call_id: str | None = None,
    ) -> ToolResult:
        #//- tra cứu contract đúng phạm vi tenant và ủy quyền cho executor tương ứng
        contract = self.get_tool(name, ctx)
        if contract is None:
            return ToolResult(
                ok=False,
                tool_name=name,
                error=f"tool '{name}' not found in scope ({ctx.project_code}, {ctx.tenant_id})",
                error_kind="not_found",
                tool_call_id=tool_call_id,
            )

        executor = self._executors.get(contract.source)
        if executor is None:
            return ToolResult(
                ok=False,
                tool_name=name,
                error=f"no executor registered for source '{contract.source}'",
                error_kind="execution_error",
                tool_call_id=tool_call_id,
            )

        return await executor.execute(contract, args, ctx, tool_call_id=tool_call_id)
