#//- executor điều phối gọi tool mcp qua ToolRegistry kèm kiểm tra cô lập project/tenant
import asyncio
import time
from typing import Any

from app.core.context import ExecutionContext
from app.core.enums import DEFAULT_TENANT_ID
from app.tools.contract import ToolContract, ToolResult
from app.tools.mcp_client.adapter import MCPClientManager
from app.tools.mcp_client.schemas import MCPServerConfig
from app.tools.registry import ToolRegistry


class MCPToolExecutor:
    #//- bộ thực thi tool nguồn mcp tôn trọng quy tắc kế thừa default cùng project_code
    def __init__(self, manager: MCPClientManager) -> None:
        self._manager = manager

    async def execute(
        self,
        contract: ToolContract,
        args: dict[str, Any],
        ctx: ExecutionContext,
        tool_call_id: str | None = None,
    ) -> ToolResult:
        #//- kiểm tra cô lập: cấm tuyệt đối chéo project; tool riêng tenant cấm tenant khác truy cập
        started = time.perf_counter()
        if not contract.project_code or ctx.project_code != contract.project_code:
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error="không được phép gọi mcp tool chéo project",
                error_kind="forbidden_permission",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )

        owner_tenant = contract.normalized_tenant_id
        #//- tool gắn ở default được phép dùng chung cho cả default lẫn loc_* trong cùng project_code
        if owner_tenant != DEFAULT_TENANT_ID and ctx.tenant_id != owner_tenant:
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=f"không được phép gọi mcp tool riêng của tenant '{owner_tenant}' từ '{ctx.tenant_id}'",
                error_kind="forbidden_permission",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )

        server_id = str(contract.metadata.get("mcp_server_id") or "").strip()
        remote_tool_name = str(contract.metadata.get("remote_tool_name") or contract.name).strip()
        if not server_id:
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=f"mcp tool '{contract.name}' thiếu metadata.mcp_server_id",
                error_kind="validation_error",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )

        session_key = (contract.project_code, owner_tenant, server_id)
        try:
            ok, output, error_msg = await self._manager.call_tool(
                session_key,
                remote_tool_name,
                args,
                timeout_seconds=contract.timeout_seconds,
            )
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            if not ok:
                return ToolResult(
                    ok=False,
                    tool_name=contract.name,
                    error=error_msg or "mcp tool execution failed",
                    error_kind="execution_error",
                    latency_ms=latency_ms,
                    tool_call_id=tool_call_id,
                )
            return ToolResult(
                ok=True,
                tool_name=contract.name,
                output=output,
                latency_ms=latency_ms,
                tool_call_id=tool_call_id,
            )
        except asyncio.TimeoutError:
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=f"timeout khi gọi mcp tool '{contract.name}'",
                error_kind="timeout",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )
        except Exception as exc:
            return ToolResult(
                ok=False,
                tool_name=contract.name,
                error=str(exc),
                error_kind="execution_error",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                tool_call_id=tool_call_id,
            )


async def register_mcp_server(
    registry: ToolRegistry,
    manager: MCPClientManager,
    config: MCPServerConfig,
) -> list[ToolContract]:
    #//- discover tool từ 1 mcp server, gắn executor 'mcp' và đăng ký vào ToolRegistry
    executor = MCPToolExecutor(manager)
    registry.register_executor("mcp", executor)
    contracts = await manager.discover_tools(config)
    for contract in contracts:
        registry.register_tool(contract)
    return contracts
