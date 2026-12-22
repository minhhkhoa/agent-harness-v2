#//- unit và stdio integration test nghiệm thu cho slice 4c (mcp client adapter)
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.context import ExecutionContext
from app.tools import ToolRegistry
from app.tools.mcp_client import (
    MCPClientManager,
    MCPServerConfig,
    MCPToolExecutor,
    register_mcp_server,
)


class _FakeMCPSession:
    #//- session mcp giả lập để kiểm tra cô lập tenant, prefix và annotations
    def __init__(self, tools: list[SimpleNamespace], tag: str = "s1") -> None:
        self._tools = tools
        self._tag = tag
        self.called: list[tuple[str, dict[str, object]]] = []

    async def list_tools(self) -> SimpleNamespace:
        return SimpleNamespace(tools=self._tools)

    async def call_tool(self, name: str, args: dict[str, object]) -> SimpleNamespace:
        self.called.append((name, args))
        return SimpleNamespace(
            isError=False,
            structuredContent={"session": self._tag, "tool": name, "args": args},
            content=[],
        )


def test_mcp_server_config_validates_all_three_transports() -> None:
    #//- kiểm tra cấu hình hợp lệ cho đủ 3 transport: stdio, sse, streamable_http
    s_stdio = MCPServerConfig(
        server_id="srv_stdio",
        project_code="demo",
        transport="stdio",
        command=sys.executable,
        args=["-V"],
    )
    assert s_stdio.default_access_level == "write"
    assert s_stdio.tenant_id == "default"

    s_sse = MCPServerConfig(
        server_id="srv_sse",
        project_code="demo",
        transport="sse",
        url="https://mcp.example.com/sse",
    )
    assert s_sse.transport == "sse"

    s_http = MCPServerConfig(
        server_id="srv_http",
        project_code="demo",
        transport="streamable_http",
        url="https://mcp.example.com/mcp",
    )
    assert s_http.transport == "streamable_http"

    with pytest.raises(ValueError):
        MCPServerConfig(server_id="bad_stdio", project_code="demo", transport="stdio")
    with pytest.raises(ValueError):
        MCPServerConfig(server_id="bad_http", project_code="demo", transport="streamable_http")


async def test_prefix_prevents_collision_and_annotations_map_access_level() -> None:
    #//- chống đè tên khi 2 server cùng có tool 'search' và đọc đúng annotations
    created_sessions: dict[tuple[str, str, str], _FakeMCPSession] = {}

    async def factory(config: MCPServerConfig, stack: object) -> _FakeMCPSession:
        tools = [
            SimpleNamespace(
                name="search",
                description=f"search from {config.server_id}",
                inputSchema={"type": "object", "properties": {"q": {"type": "string"}}},
                annotations={"readOnlyHint": True} if config.server_id == "crm" else None,
            ),
            SimpleNamespace(
                name="delete_record",
                description="delete",
                inputSchema={"type": "object", "properties": {}},
                annotations={"destructiveHint": True},
            ),
        ]
        sess = _FakeMCPSession(tools, tag=config.server_id)
        created_sessions[config.session_key] = sess
        return sess

    manager = MCPClientManager(session_factory=factory)
    registry = ToolRegistry()

    crm_cfg = MCPServerConfig(
        server_id="crm",
        project_code="demo",
        tenant_id="default",
        transport="streamable_http",
        url="https://crm.example.com/mcp",
        tool_name_prefix="crm__",
    )
    erp_cfg = MCPServerConfig(
        server_id="erp",
        project_code="demo",
        tenant_id="default",
        transport="streamable_http",
        url="https://erp.example.com/mcp",
        tool_name_prefix="erp__",
    )

    await register_mcp_server(registry, manager, crm_cfg)
    await register_mcp_server(registry, manager, erp_cfg)

    ctx_loc = ExecutionContext(project_code="demo", tenant_id="loc_01")
    crm_search = registry.get_tool("crm__search", ctx_loc)
    erp_search = registry.get_tool("erp__search", ctx_loc)
    crm_delete = registry.get_tool("crm__delete_record", ctx_loc)

    assert crm_search is not None and crm_search.access_level == "read"
    assert crm_search.metadata["remote_tool_name"] == "search"
    #//- không có annotations -> fallback default_access_level='write' (không mặc định read)
    assert erp_search is not None and erp_search.access_level == "write"
    #//- destructiveHint=True -> destructive + requires_hitl=True
    assert crm_delete is not None and crm_delete.access_level == "destructive" and crm_delete.requires_hitl is True

    #//- loc_01 gọi được tool mcp gắn ở default cùng project_code
    res = await registry.execute("crm__search", {"q": "abc"}, ctx_loc)
    assert res.ok is True
    assert res.output == {"session": "crm", "tool": "search", "args": {"q": "abc"}}


async def test_mcp_tenant_isolation_and_separate_sessions() -> None:
    #//- 2 tenant cùng server_id phải tạo 2 session riêng; chặn chéo tenant và chéo project
    session_counter = 0

    async def factory(config: MCPServerConfig, stack: object) -> _FakeMCPSession:
        nonlocal session_counter
        session_counter += 1
        tools = [
            SimpleNamespace(
                name="get_secret",
                description="tenant secret",
                inputSchema={"type": "object", "properties": {}},
                annotations={"readOnlyHint": True},
            )
        ]
        return _FakeMCPSession(tools, tag=f"{config.tenant_id}_{session_counter}")

    manager = MCPClientManager(session_factory=factory)
    registry = ToolRegistry()

    cfg_1 = MCPServerConfig(
        server_id="vault",
        project_code="demo",
        tenant_id="loc_01",
        transport="streamable_http",
        url="https://vault.example.com/mcp",
    )
    cfg_2 = MCPServerConfig(
        server_id="vault",
        project_code="demo",
        tenant_id="loc_02",
        transport="streamable_http",
        url="https://vault.example.com/mcp",
    )
    await register_mcp_server(registry, manager, cfg_1)
    await register_mcp_server(registry, manager, cfg_2)

    assert session_counter == 2

    res_1 = await registry.execute("get_secret", {}, ExecutionContext(project_code="demo", tenant_id="loc_01"))
    res_2 = await registry.execute("get_secret", {}, ExecutionContext(project_code="demo", tenant_id="loc_02"))
    assert res_1.output["session"] == "loc_01_1"
    assert res_2.output["session"] == "loc_02_2"

    #//- gọi trực tiếp contract của loc_01 bằng ctx của loc_02 hoặc project khác phải bị chặn
    executor = MCPToolExecutor(manager)
    contract_loc1 = registry.get_tool("get_secret", ExecutionContext(project_code="demo", tenant_id="loc_01"))
    assert contract_loc1 is not None

    cross_tenant = await executor.execute(
        contract_loc1,
        {},
        ExecutionContext(project_code="demo", tenant_id="loc_02"),
    )
    assert cross_tenant.ok is False and cross_tenant.error_kind == "forbidden_permission"

    cross_project = await executor.execute(
        contract_loc1,
        {},
        ExecutionContext(project_code="other_project", tenant_id="loc_01"),
    )
    assert cross_project.ok is False and cross_project.error_kind == "forbidden_permission"

    await manager.close_all()


async def test_mcp_real_stdio_server_end_to_end() -> None:
    #//- gọi thật qua transport stdio tới mcp server mẫu để verify chữ ký thật của mcp sdk
    fixture_path = Path(__file__).resolve().parent.parent / "fixtures" / "sample_mcp_server.py"
    manager = MCPClientManager()
    registry = ToolRegistry()

    cfg = MCPServerConfig(
        server_id="sample",
        project_code="demo",
        tenant_id="default",
        transport="stdio",
        command=sys.executable,
        args=[str(fixture_path)],
        tool_name_prefix="sample__",
        timeout_seconds=15.0,
    )

    try:
        contracts = await register_mcp_server(registry, manager, cfg)
        names = {c.name for c in contracts}
        assert "sample__echo_ping" in names
        assert "sample__wipe_temp" in names

        ctx = ExecutionContext(project_code="demo", tenant_id="loc_01")
        ping_tool = registry.get_tool("sample__echo_ping", ctx)
        wipe_tool = registry.get_tool("sample__wipe_temp", ctx)
        assert ping_tool is not None and ping_tool.access_level == "read"
        assert wipe_tool is not None and wipe_tool.access_level == "destructive" and wipe_tool.requires_hitl is True

        res = await registry.execute("sample__echo_ping", {"message": "hello"}, ctx)
        assert res.ok is True
        #//- fastmcp tự gói giá trị trả về kiểu str vào structuredContent={"result": ...}
        assert res.output == {"result": "pong:hello"}
    finally:
        await manager.close_all()
