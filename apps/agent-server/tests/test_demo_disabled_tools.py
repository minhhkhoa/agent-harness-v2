#//- bộ unit test xác minh tính năng bật/tắt tool (metadata.disabled_tools) cho demo không làm rò rỉ tool và không nới quyền rbac
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, EcosystemResponse
from app.llm.contract import LLMChunk, LLMResponse
from app.runtime.pipeline import ExecutionPipeline
from app.runtime.virtual_workers import run_virtual_worker
from app.tools.builtin.executor import get_builtin_tool_contracts
from app.tools.contract import ToolResult


class _StubGateway:
    #//- gateway giả lập ghi nhận danh sách tools thực sự gửi lên llm
    def __init__(self, reply: str = "tự trả lời không dùng tool") -> None:
        self._reply = reply
        self.calls: list[dict[str, Any]] = []

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        self.calls.append({"messages": messages, "tools": tools, "feature": feature})
        return LLMResponse(content=self._reply, model="stub-model")

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]:
        if False:
            yield LLMChunk()


def _make_ctx() -> ExecutionContext:
    #//- tạo ExecutionContext chuẩn cho test
    return ExecutionContext(project_code="demo", tenant_id="default", session_id="sess-demo-tool")


def test_extract_disabled_tools_parses_cleanly() -> None:
    #//- kiểm tra trích xuất danh sách tool bị tắt từ metadata an toàn với input rỗng hoặc sai kiểu
    assert ExecutionPipeline._extract_disabled_tools(None) == frozenset()
    assert ExecutionPipeline._extract_disabled_tools({}) == frozenset()
    assert ExecutionPipeline._extract_disabled_tools({"disabled_tools": "calculate_math"}) == frozenset()
    assert ExecutionPipeline._extract_disabled_tools(
        {"disabled_tools": [" calculate_math ", "", 123, "get_current_time"]}
    ) == frozenset({"calculate_math", "get_current_time"})


def test_route_and_filter_tools_excludes_disabled_calculate_math() -> None:
    #//- tắt calculate_math thì intent MATH không còn thấy hay chọn tool calculate_math nữa
    pipeline = ExecutionPipeline(registry=None, llm_gateway=None)  # type: ignore[arg-type]
    ctx = _make_ctx()
    agent = AgentMetadata(id="ag_main", project_code="demo", name="Main Agent", tool_ids=[])
    eco = EcosystemResponse(
        project_code="demo", tenant_id="default", agents=[agent], tools=[], rag_datasets=[]
    )

    step_on, _dec_on, merged_on = pipeline._route_and_filter_tools(
        ctx, agent, eco, {}, "123456 * 789654 bằng bao nhiêu?"
    )
    assert "calculate_math" in merged_on
    assert "calculate_math" in step_on.metadata["selected_tools"]

    step_off, _dec_off, merged_off = pipeline._route_and_filter_tools(
        ctx,
        agent,
        eco,
        {},
        "123456 * 789654 bằng bao nhiêu?",
        disabled_tools=frozenset({"calculate_math"}),
    )
    assert "calculate_math" not in merged_off
    assert "calculate_math" not in step_off.metadata["allowed_tools"]
    assert "calculate_math" not in step_off.metadata["selected_tools"]
    assert step_off.metadata["disabled_tools"] == ["calculate_math"]


def test_route_and_filter_tools_disable_all_leaves_zero_tools() -> None:
    #//- tắt toàn bộ built-in tools thì allowed_tools và selected_tools đều rỗng (chế độ no-tool)
    pipeline = ExecutionPipeline(registry=None, llm_gateway=None)  # type: ignore[arg-type]
    ctx = _make_ctx()
    agent = AgentMetadata(id="ag_main", project_code="demo", name="Main Agent", tool_ids=[])
    eco = EcosystemResponse(
        project_code="demo", tenant_id="default", agents=[agent], tools=[], rag_datasets=[]
    )
    all_builtin_names = frozenset(c.name for c in get_builtin_tool_contracts())

    step, _dec, merged = pipeline._route_and_filter_tools(
        ctx,
        agent,
        eco,
        {},
        "123456 * 789654 bằng bao nhiêu?",
        disabled_tools=all_builtin_names,
    )
    assert merged == {}
    assert step.metadata["allowed_tools"] == []
    assert step.metadata["selected_tools"] == []


@pytest.mark.asyncio
async def test_virtual_worker_analyst_sends_no_tools_when_all_disabled() -> None:
    #//- khi tắt toàn bộ tool của analyst worker, llm nhận tools=None và tự trả lời không gọi tool
    gateway = _StubGateway(reply="khoảng 97 tỷ")

    async def _never_called_tool(name: str, _args: dict[str, Any], _ctx: ExecutionContext) -> ToolResult:
        raise AssertionError(f"không được gọi tool {name} khi đã bị tắt")

    handoff = await run_virtual_worker(
        worker_name="analyst",
        task="Tính 123456 * 789654",
        ctx=_make_ctx(),
        llm_gateway=gateway,
        tool_runner=_never_called_tool,
        disabled_tools=frozenset({"calculate_math", "get_current_time", "calculate_relative_date"}),
    )
    assert handoff.status == "success"
    assert handoff.selected_tools == []
    assert len(gateway.calls) == 1
    assert gateway.calls[0]["tools"] is None


def test_runtime_time_message_skipped_when_get_current_time_disabled() -> None:
    #//- khi tắt get_current_time thì không tiêm ngày giờ hệ thống vào prompt để llm không biết thời gian hiện tại
    pipeline = ExecutionPipeline(registry=None, llm_gateway=None)  # type: ignore[arg-type]
    ctx = _make_ctx()
    assert pipeline._resolve_runtime_time_message(ctx, frozenset()) is not None
    assert pipeline._resolve_runtime_time_message(ctx, frozenset({"get_current_time"})) is None
