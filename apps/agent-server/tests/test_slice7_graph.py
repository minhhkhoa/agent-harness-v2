#//- bộ unit test cho dynamic langgraph stategraph, pre-rag node, handoff rbac và anti-loop (slice 7.4)
from collections.abc import AsyncIterator
from typing import Any

from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, RolePolicy
from app.llm.contract import LLMChunk, LLMResponse, ToolCallRecord
from app.routing.schemas import RoutingDecision
from app.runtime.graph_builder import HANDOFF_TOOL_NAME, build_agent_graph
from app.runtime.graph_schemas import AgentGraphState, StructuredHandoff
from app.runtime.target_resolver import resolve_target
from app.tools.contract import ToolResult


class _StubLLMGateway:
    #//- llm giả lập trả lần lượt các response đã cấu hình sẵn và đếm số lần gọi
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
        self.calls.append({"messages": list(messages), "tools": tools, "feature": feature})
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


def _make_ctx(role_code: str = "customer") -> ExecutionContext:
    #//- tạo ExecutionContext mẫu cho test stategraph
    return ExecutionContext(
        project_code="demo",
        tenant_id="loc_01",
        session_id="sess-74",
        role_code=role_code,
    )


def _make_agents() -> list[AgentMetadata]:
    #//- danh sách agent mẫu gồm public và admin
    return [
        AgentMetadata(id="sales", name="Sales", description="Tư vấn bán hàng", access_level="PUBLIC"),
        AgentMetadata(id="admin_bot", name="Admin Bot", description="Quản trị nội bộ", access_level="ADMIN"),
    ]


async def _noop_tool_runner(name: str, args: dict[str, Any], ctx: ExecutionContext) -> ToolResult:
    return ToolResult(ok=True, tool_name=name, output={"ok": True})


async def _noop_db_worker(
    agent: AgentMetadata,
    task: str,
    selected_tools: list[str],
    ctx: ExecutionContext,
) -> StructuredHandoff:
    return StructuredHandoff(
        from_agent="supervisor",
        to_agent=agent.id,
        task=task,
        result_summary=f"done by {agent.id}",
    )


async def test_graph_direct_agent_skips_pre_rag_for_chitchat() -> None:
    #//- câu chào hỏi đi thẳng direct_agent và không gọi pre-rag
    agents = _make_agents()
    target = resolve_target(
        accessible_agents=agents,
        routing_decision=RoutingDecision(intent="CHITCHAT", confidence=0.95, matched_layer="regex"),
    )
    rag_called = False

    async def _rag(query: str, ctx: ExecutionContext) -> str | None:
        nonlocal rag_called
        rag_called = True
        return "tài liệu không nên nạp"

    async def _direct(agent: AgentMetadata, state: AgentGraphState, ctx: ExecutionContext) -> str:
        assert state.get("pre_rag_context") is None
        return f"Chào từ {agent.id}"

    graph = build_agent_graph(
        ctx=_make_ctx(),
        llm_gateway=_StubLLMGateway([]),
        accessible_agents=agents,
        target_resolution=target,
        tool_runner=_noop_tool_runner,
        direct_agent_runner=_direct,
        db_worker_runner=_noop_db_worker,
        knowledge_retriever=_rag,
    )
    result = await graph.ainvoke({"user_message": "xin chào", "target_resolution": target})
    assert rag_called is False
    assert result["final_reply"] == "Chào từ sales"
    assert result["should_stop"] is True


async def test_graph_direct_agent_loads_pre_rag_for_knowledge() -> None:
    #//- câu hỏi tri thức đi direct_agent và có nạp trước pre_rag_context
    agents = _make_agents()
    target = resolve_target(
        accessible_agents=agents,
        routing_decision=RoutingDecision(intent="KNOWLEDGE", confidence=0.9, matched_layer="regex"),
    )

    async def _rag(query: str, ctx: ExecutionContext) -> str | None:
        return "Chính sách bảo hành 12 tháng"

    async def _direct(agent: AgentMetadata, state: AgentGraphState, ctx: ExecutionContext) -> str:
        return f"Dựa vào: {state.get('pre_rag_context')}"

    graph = build_agent_graph(
        ctx=_make_ctx(),
        llm_gateway=_StubLLMGateway([]),
        accessible_agents=agents,
        target_resolution=target,
        tool_runner=_noop_tool_runner,
        direct_agent_runner=_direct,
        db_worker_runner=_noop_db_worker,
        knowledge_retriever=_rag,
    )
    result = await graph.ainvoke({"user_message": "bảo hành bao lâu", "target_resolution": target})
    assert result["final_reply"] == "Dựa vào: Chính sách bảo hành 12 tháng"


async def test_graph_pre_rag_exception_does_not_crash_flow() -> None:
    #//- nếu nguồn rag gặp lỗi thì bỏ qua an toàn, không làm sập lượt chạy
    agents = _make_agents()
    target = resolve_target(
        accessible_agents=agents,
        routing_decision=RoutingDecision(intent="KNOWLEDGE", confidence=0.9, matched_layer="regex"),
    )

    async def _broken_rag(query: str, ctx: ExecutionContext) -> str | None:
        raise RuntimeError("rag timeout")

    async def _direct(agent: AgentMetadata, state: AgentGraphState, ctx: ExecutionContext) -> str:
        return "vẫn trả lời bình thường" if state.get("pre_rag_context") is None else "unexpected"

    graph = build_agent_graph(
        ctx=_make_ctx(),
        llm_gateway=_StubLLMGateway([]),
        accessible_agents=agents,
        target_resolution=target,
        tool_runner=_noop_tool_runner,
        direct_agent_runner=_direct,
        db_worker_runner=_noop_db_worker,
        knowledge_retriever=_broken_rag,
    )
    result = await graph.ainvoke({"user_message": "hỏi giá", "target_resolution": target})
    assert result["final_reply"] == "vẫn trả lời bình thường"


async def test_graph_supervisor_handoffs_to_virtual_worker() -> None:
    #//- supervisor handoff sang virtual worker analyst, nhận handoff json và tổng hợp kết quả
    agents = _make_agents()
    target = resolve_target(
        accessible_agents=agents,
        routing_decision=RoutingDecision(intent="COMPLEX", confidence=0.9, matched_layer="regex"),
    )
    llm = _StubLLMGateway(
        [
            #//- lượt supervisor yêu cầu handoff sang analyst
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRecord(
                        id="h1",
                        name=HANDOFF_TOOL_NAME,
                        arguments={"to_agent": "analyst", "task": "Tính 10 * 5"},
                    )
                ],
            ),
            #//- lượt worker analyst gọi tool calculate_math
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRecord(
                        id="t1",
                        name="calculate_math",
                        arguments={"expression": "10 * 5"},
                    )
                ],
            ),
            #//- lượt worker tổng hợp kết quả tool
            LLMResponse(content="Kết quả tính toán là 50."),
        ]
    )

    async def _tool_runner(name: str, args: dict[str, Any], ctx: ExecutionContext) -> ToolResult:
        return ToolResult(ok=True, tool_name=name, output={"value": 50})

    async def _unused_direct(agent: AgentMetadata, state: AgentGraphState, ctx: ExecutionContext) -> str:
        raise AssertionError("direct_agent must not run in virtual_team mode")

    graph = build_agent_graph(
        ctx=_make_ctx(),
        llm_gateway=llm,
        accessible_agents=agents,
        target_resolution=target,
        tool_runner=_tool_runner,
        direct_agent_runner=_unused_direct,
        db_worker_runner=_noop_db_worker,
    )
    result = await graph.ainvoke({"user_message": "tính 10 * 5 giúp tôi", "target_resolution": target})
    assert result["final_reply"] == "Kết quả tính toán là 50."
    assert len(result["handoffs"]) == 1
    assert result["handoffs"][0].to_agent == "analyst"
    assert result["handoffs"][0].status == "success"


async def test_graph_supervisor_blocks_unauthorized_handoff() -> None:
    #//- supervisor cố chuyển giao sang agent admin khi role=customer -> chặn và ghi denied
    agents = _make_agents()
    target = resolve_target(
        accessible_agents=agents,
        routing_decision=RoutingDecision(intent="ACTION", confidence=0.9, matched_layer="regex"),
    )
    policy = RolePolicy(admin_roles=["admin"], internal_roles=["staff"])
    llm = _StubLLMGateway(
        [
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRecord(
                        id="h1",
                        name=HANDOFF_TOOL_NAME,
                        arguments={"to_agent": "admin_bot", "task": "xem cấu hình"},
                    )
                ],
            )
        ]
    )

    async def _never_db_worker(
        agent: AgentMetadata,
        task: str,
        selected_tools: list[str],
        ctx: ExecutionContext,
    ) -> StructuredHandoff:
        raise AssertionError("db worker must not execute when handoff is denied")

    graph = build_agent_graph(
        ctx=_make_ctx(role_code="customer"),
        llm_gateway=llm,
        accessible_agents=agents,
        target_resolution=target,
        tool_runner=_noop_tool_runner,
        direct_agent_runner=lambda a, s, c: None,  # type: ignore[arg-type, return-value]
        db_worker_runner=_never_db_worker,
        role_policy=policy,
    )
    result = await graph.ainvoke({"user_message": "xem cấu hình admin", "target_resolution": target})
    assert result["handoffs"][0].status == "denied"
    assert result["handoffs"][0].error == "agent_rbac_denied"
    assert "phân quyền" in result["final_reply"]
    assert len(llm.calls) == 1


async def test_graph_worker_500_stops_immediately_anti_loop() -> None:
    #//- worker trả lỗi 500 -> dừng ngay lượt, không gọi lặp worker hoặc supervisor
    agents = _make_agents()
    target = resolve_target(
        accessible_agents=agents,
        routing_decision=RoutingDecision(intent="ACTION", confidence=0.9, matched_layer="regex"),
    )
    worker_calls = 0

    async def _failing_db_worker(
        agent: AgentMetadata,
        task: str,
        selected_tools: list[str],
        ctx: ExecutionContext,
    ) -> StructuredHandoff:
        nonlocal worker_calls
        worker_calls += 1
        return StructuredHandoff(
            from_agent="supervisor",
            to_agent=agent.id,
            task=task,
            status="error",
            error="HTTP 500 internal server error",
        )

    llm = _StubLLMGateway(
        [
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRecord(
                        id="h1",
                        name=HANDOFF_TOOL_NAME,
                        arguments={"to_agent": "sales", "task": "tạo đơn hàng"},
                    )
                ],
            )
        ]
    )

    graph = build_agent_graph(
        ctx=_make_ctx(),
        llm_gateway=llm,
        accessible_agents=agents,
        target_resolution=target,
        tool_runner=_noop_tool_runner,
        direct_agent_runner=lambda a, s, c: None,  # type: ignore[arg-type, return-value]
        db_worker_runner=_failing_db_worker,
    )
    result = await graph.ainvoke({"user_message": "tạo đơn hàng", "target_resolution": target})
    assert worker_calls == 1
    assert len(llm.calls) == 1
    assert result["handoffs"][0].status == "error"
    assert "500" in result["final_reply"]
    assert result["should_stop"] is True


async def test_graph_supervisor_preserves_conversation_context() -> None:
    #//- supervisor nhận summary và các lượt hội thoại gần nhất, bỏ system prompt agent gốc và không lặp user cuối
    agents = _make_agents()
    target = resolve_target(
        accessible_agents=agents,
        routing_decision=RoutingDecision(intent="COMPLEX", confidence=0.9, matched_layer="regex"),
    )
    llm = _StubLLMGateway([LLMResponse(content="Bạn vừa hỏi về đơn ORD-1002.")])
    graph = build_agent_graph(
        ctx=_make_ctx(),
        llm_gateway=llm,
        accessible_agents=agents,
        target_resolution=target,
        tool_runner=_noop_tool_runner,
        direct_agent_runner=lambda a, s, c: None,  # type: ignore[arg-type, return-value]
        db_worker_runner=_noop_db_worker,
    )
    state_messages = [
        {"role": "system", "content": "system prompt gốc của agent khác"},
        {"role": "system", "content": "<conversation_summary>\nKhách quan tâm đơn ORD-1002.\n</conversation_summary>"},
        {"role": "user", "content": "Kiểm tra đơn ORD-1002"},
        {"role": "assistant", "content": "Đơn ORD-1002 đang giao."},
        {"role": "user", "content": "Tôi vừa hỏi đơn nào?"},
    ]
    result = await graph.ainvoke(
        {
            "messages": state_messages,
            "user_message": "Tôi vừa hỏi đơn nào?",
            "target_resolution": target,
        }
    )
    assert result["final_reply"] == "Bạn vừa hỏi về đơn ORD-1002."
    sent = llm.calls[0]["messages"]
    assert sent[0]["role"] == "system"
    assert "system prompt gốc" not in sent[0]["content"]
    assert any("<conversation_summary>" in m["content"] for m in sent)
    assert any(m["role"] == "user" and m["content"] == "Kiểm tra đơn ORD-1002" for m in sent)
    assert any(m["role"] == "assistant" and m["content"] == "Đơn ORD-1002 đang giao." for m in sent)
    assert sum(1 for m in sent if m["role"] == "user" and m["content"] == "Tôi vừa hỏi đơn nào?") == 1
