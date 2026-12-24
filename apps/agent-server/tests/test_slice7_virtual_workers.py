#//- bộ unit test cho 3 virtual worker built-in, context isolation và quy tắc dừng ngay khi lỗi (slice 7.3)
from collections.abc import AsyncIterator
from typing import Any

from app.core.context import ExecutionContext
from app.llm.contract import LLMChunk, LLMResponse, ToolCallRecord
from app.runtime.virtual_workers import (
    get_virtual_worker_spec,
    list_virtual_worker_specs,
    run_virtual_worker,
)
from app.tools.contract import ToolResult


class _StubLLMGateway:
    #//- llm giả lập ghi lại toàn bộ messages và tools mà worker thực sự nhận được
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": list(messages),
                "tools": list(tools) if tools is not None else None,
                "feature": feature,
            }
        )
        return self._responses.pop(0)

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
    #//- tạo ExecutionContext mẫu cho test virtual worker
    return ExecutionContext(project_code="demo", tenant_id="loc_01", session_id="sess-73")


def test_builtin_worker_specs_have_expected_tools() -> None:
    #//- kiểm tra đủ 3 worker built-in và ranh giới tool từng worker không chồng chéo
    specs = list_virtual_worker_specs()
    assert {s.name for s in specs} == {"web_researcher", "analyst", "image_analyst"}
    assert set(get_virtual_worker_spec("web_researcher").tool_names) == {"search_web", "fetch_web_page"}  # type: ignore[union-attr]
    assert set(get_virtual_worker_spec("analyst").tool_names) == {  # type: ignore[union-attr]
        "calculate_math",
        "get_current_time",
        "calculate_relative_date",
    }
    assert set(get_virtual_worker_spec("image_analyst").tool_names) == {"analyze_image"}  # type: ignore[union-attr]


async def test_virtual_worker_context_isolation_and_tool_scoping() -> None:
    #//- đảm bảo worker chỉ nhận system_prompt + task mới tinh và đúng danh sách tool được phép
    llm = _StubLLMGateway(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCallRecord(id="tc1", name="calculate_math", arguments={"expression": "2+3"})],
                model="mock-model",
            ),
            LLMResponse(content="Kết quả là 5", model="mock-model"),
        ]
    )

    called_tools: list[tuple[str, dict[str, Any]]] = []

    async def _tool_runner(name: str, args: dict[str, Any], ctx: ExecutionContext) -> ToolResult:
        called_tools.append((name, args))
        return ToolResult(ok=True, tool_name=name, output={"result": 5})

    handoff = await run_virtual_worker(
        worker_name="analyst",
        task="Tính giúp 2+3",
        ctx=_make_ctx(),
        llm_gateway=llm,
        tool_runner=_tool_runner,
    )

    assert handoff.status == "success"
    assert handoff.to_agent == "analyst"
    assert handoff.selected_tools == ["calculate_math"]
    assert handoff.result_summary == "Kết quả là 5"
    assert called_tools == [("calculate_math", {"expression": "2+3"})]

    #//- kiểm tra lần gọi đầu chỉ có 2 messages (system + user) và chỉ thấy tool của analyst
    first_call = llm.calls[0]
    assert [m["role"] for m in first_call["messages"]] == ["system", "user"]
    tool_names = {t["function"]["name"] for t in first_call["tools"]}
    assert tool_names == {"calculate_math", "get_current_time", "calculate_relative_date"}
    #//- lần gọi tổng hợp cuối không còn cấp tool để tránh lặp vô hạn
    assert llm.calls[1]["tools"] is None


async def test_virtual_worker_stops_immediately_on_tool_500() -> None:
    #//- khi tool trả lỗi 500 thì dừng ngay trong lượt và trả status=error (không retry/không gọi llm lần 2)
    llm = _StubLLMGateway(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCallRecord(id="tc1", name="search_web", arguments={"query": "tin moi"})],
                model="mock-model",
            )
        ]
    )
    run_count = 0

    async def _failing_runner(name: str, args: dict[str, Any], ctx: ExecutionContext) -> ToolResult:
        nonlocal run_count
        run_count += 1
        return ToolResult(
            ok=False,
            tool_name=name,
            error="upstream 500 internal server error",
            error_kind="upstream_error",
            status_code=500,
        )

    handoff = await run_virtual_worker(
        worker_name="web_researcher",
        task="Tìm tin mới",
        ctx=_make_ctx(),
        llm_gateway=llm,
        tool_runner=_failing_runner,
    )

    assert handoff.status == "error"
    assert "500" in (handoff.error or "")
    assert run_count == 1
    assert len(llm.calls) == 1


async def test_virtual_worker_denies_out_of_scope_tool_call() -> None:
    #//- chặn nếu llm cố gọi tool ngoài phạm vi của worker (vd image_analyst gọi search_web)
    llm = _StubLLMGateway(
        [
            LLMResponse(
                content="",
                tool_calls=[ToolCallRecord(id="tc1", name="search_web", arguments={"query": "abc"})],
                model="mock-model",
            )
        ]
    )

    async def _never_called(name: str, args: dict[str, Any], ctx: ExecutionContext) -> ToolResult:
        raise AssertionError("tool_runner must not be called for out-of-scope tool")

    handoff = await run_virtual_worker(
        worker_name="image_analyst",
        task="Phân tích ảnh",
        ctx=_make_ctx(),
        llm_gateway=llm,
        tool_runner=_never_called,
    )

    assert handoff.status == "denied"
    assert "not permitted" in (handoff.error or "")


async def test_virtual_worker_unknown_name_returns_error() -> None:
    #//- trả lỗi rõ ràng khi gọi tên virtual worker không tồn tại
    llm = _StubLLMGateway([])

    async def _unused(name: str, args: dict[str, Any], ctx: ExecutionContext) -> ToolResult:
        return ToolResult(ok=True, tool_name=name, output={})

    handoff = await run_virtual_worker(
        worker_name="unknown_bot",
        task="làm gì đó",
        ctx=_make_ctx(),
        llm_gateway=llm,
        tool_runner=_unused,
    )
    assert handoff.status == "error"
    assert "not found" in (handoff.error or "")
