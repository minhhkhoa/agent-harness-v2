#//- quản lý kết nối mcp client (stdio, sse, streamable_http) cô lập theo (project_code, tenant_id)
import asyncio
import json
from contextlib import AsyncExitStack
from typing import Any, Awaitable, Callable

from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

from app.core.enums import ToolAccessLevel, ToolExecutionMode, ToolSource
from app.tools.contract import ToolContract
from app.tools.mcp_client.schemas import MCPServerConfig

MCPSessionKey = tuple[str, str, str]
SessionFactory = Callable[[MCPServerConfig, AsyncExitStack], Awaitable[Any]]


def _resolve_tool_access_level(
    remote_tool: Any,
    fallback: ToolAccessLevel,
) -> ToolAccessLevel:
    #//- đọc annotations (destructiveHint / readOnlyHint) từ mcp tool nếu server khai báo
    annotations = getattr(remote_tool, "annotations", None)
    if annotations is not None:
        destructive_hint = (
            annotations.get("destructiveHint")
            if isinstance(annotations, dict)
            else getattr(annotations, "destructiveHint", None)
        )
        read_only_hint = (
            annotations.get("readOnlyHint")
            if isinstance(annotations, dict)
            else getattr(annotations, "readOnlyHint", None)
        )
        if destructive_hint is True:
            return ToolAccessLevel.DESTRUCTIVE
        if read_only_hint is True:
            return ToolAccessLevel.READ
        if read_only_hint is False:
            return ToolAccessLevel.WRITE
    return fallback


def _extract_input_schema(remote_tool: Any) -> dict[str, Any]:
    #//- trích xuất json schema đầu vào từ đối tượng tool trả về bởi mcp sdk
    schema = getattr(remote_tool, "inputSchema", None) or getattr(remote_tool, "input_schema", None)
    if isinstance(schema, dict) and schema:
        return schema
    return {"type": "object", "properties": {}}


def _normalize_call_output(call_result: Any) -> tuple[bool, Any, str | None]:
    #//- chuẩn hóa kết quả từ session.call_tool thành (is_ok, output, error_message)
    is_error = bool(getattr(call_result, "isError", False))
    structured = getattr(call_result, "structuredContent", None)
    if structured is not None and not is_error:
        return True, structured, None

    contents = getattr(call_result, "content", None) or []
    texts: list[str] = []
    for item in contents:
        text = getattr(item, "text", None)
        if text is None and isinstance(item, dict):
            text = item.get("text")
        if text is not None:
            texts.append(str(text))

    joined = "\n".join(texts).strip()
    if is_error:
        return False, None, joined or "mcp tool returned error"

    if joined:
        try:
            return True, json.loads(joined), None
        except ValueError:
            return True, joined, None
    return True, "", None


async def _default_session_factory(config: MCPServerConfig, stack: AsyncExitStack) -> ClientSession:
    #//- mở kết nối mcp theo đúng transport chuẩn (stdio / sse / streamable_http)
    if config.transport == "stdio":
        params = StdioServerParameters(
            command=config.command or "",
            args=list(config.args),
            env=config.env,
        )
        read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
    elif config.transport == "sse":
        read_stream, write_stream = await stack.enter_async_context(
            sse_client(
                config.url or "",
                headers=config.headers or None,
                timeout=config.timeout_seconds,
            )
        )
    else:
        read_stream, write_stream, _get_session_id = await stack.enter_async_context(
            streamablehttp_client(
                config.url or "",
                headers=config.headers or None,
                timeout=config.timeout_seconds,
            )
        )

    session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
    await session.initialize()
    return session


class MCPClientManager:
    #//- quản lý vòng đời các session mcp tách biệt tuyệt đối theo (project_code, tenant_id, server_id)
    def __init__(self, session_factory: SessionFactory | None = None) -> None:
        self._session_factory = session_factory or _default_session_factory
        self._configs: dict[MCPSessionKey, MCPServerConfig] = {}
        self._sessions: dict[MCPSessionKey, Any] = {}
        self._stacks: dict[MCPSessionKey, AsyncExitStack] = {}
        self._locks: dict[MCPSessionKey, asyncio.Lock] = {}

    def _get_lock(self, key: MCPSessionKey) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def get_or_connect(self, config: MCPServerConfig) -> Any:
        #//- tái sử dụng session trong cùng khóa (project_code, tenant_id, server_id), cấm chia sẻ chéo tenant
        key = config.session_key
        async with self._get_lock(key):
            existing = self._sessions.get(key)
            if existing is not None:
                return existing

            stack = AsyncExitStack()
            try:
                session = await self._session_factory(config, stack)
            except Exception:
                await stack.aclose()
                raise

            self._configs[key] = config
            self._stacks[key] = stack
            self._sessions[key] = session
            return session

    async def discover_tools(self, config: MCPServerConfig) -> list[ToolContract]:
        #//- tự động discover danh sách tool từ mcp server và bọc thành ToolContract(source='mcp')
        session = await self.get_or_connect(config)
        list_result = await asyncio.wait_for(session.list_tools(), timeout=config.timeout_seconds)
        remote_tools = getattr(list_result, "tools", None) or []

        contracts: list[ToolContract] = []
        for remote_tool in remote_tools:
            remote_name = str(getattr(remote_tool, "name", "") or "").strip()
            if not remote_name:
                continue
            local_name = config.resolve_local_tool_name(remote_name)
            access_level = _resolve_tool_access_level(remote_tool, config.default_access_level)
            description = str(getattr(remote_tool, "description", "") or "")
            contracts.append(
                ToolContract(
                    tool_id=f"mcp:{config.server_id}:{remote_name}",
                    name=local_name,
                    description=description,
                    input_schema=_extract_input_schema(remote_tool),
                    access_level=access_level,
                    source=ToolSource.MCP,
                    execution_mode=ToolExecutionMode.LOCAL,
                    timeout_seconds=config.timeout_seconds,
                    requires_hitl=(access_level == ToolAccessLevel.DESTRUCTIVE),
                    project_code=config.project_code,
                    tenant_id=config.tenant_id,
                    metadata={
                        "mcp_server_id": config.server_id,
                        "mcp_transport": config.transport,
                        "remote_tool_name": remote_name,
                        "mcp_owner_tenant_id": config.tenant_id,
                    },
                )
            )
        return contracts

    async def call_tool(
        self,
        key: MCPSessionKey,
        remote_tool_name: str,
        args: dict[str, Any],
        timeout_seconds: float | None = None,
    ) -> tuple[bool, Any, str | None]:
        #//- gọi tool trên đúng session mcp đã cô lập theo khóa (project_code, tenant_id, server_id)
        session = self._sessions.get(key)
        if session is None:
            config = self._configs.get(key)
            if config is None:
                return False, None, f"mcp session '{key}' chưa được đăng ký"
            session = await self.get_or_connect(config)

        timeout = timeout_seconds or (self._configs[key].timeout_seconds if key in self._configs else 30.0)
        result = await asyncio.wait_for(
            session.call_tool(remote_tool_name, args),
            timeout=timeout,
        )
        return _normalize_call_output(result)

    async def close_server(self, key: MCPSessionKey) -> None:
        #//- đóng sạch 1 kết nối mcp và giải phóng subprocess/stream liên quan
        stack = self._stacks.pop(key, None)
        self._sessions.pop(key, None)
        if stack is not None:
            await stack.aclose()

    async def close_tenant(self, project_code: str, tenant_id: str) -> None:
        #//- đóng toàn bộ session mcp thuộc 1 (project_code, tenant_id)
        keys = [k for k in list(self._stacks.keys()) if k[0] == project_code and k[1] == tenant_id]
        for key in keys:
            await self.close_server(key)

    async def close_all(self) -> None:
        #//- đóng sạch toàn bộ kết nối mcp khi tắt ứng dụng
        for key in list(self._stacks.keys()):
            await self.close_server(key)
