#//- bộ trajectory eval 20 case kiểm thử nghiệm thu toàn diện multi-agent graph, anti-loop và hitl (slice 7.6)
import json
from pathlib import Path
from typing import Any

import pytest

from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata
from app.llm.contract import LLMResponse, ToolCallRecord
from app.routing.schemas import RoutingDecision
from app.runtime.graph_builder import build_agent_graph
from app.runtime.graph_schemas import ResumeRequest, StructuredHandoff
from app.runtime.hitl import RedisApprovalStore, resolve_hitl_decision
from app.runtime.target_resolver import resolve_target
from app.tools.contract import ToolContract, ToolResult

_DATASET_PATH = (
    Path(__file__).resolve().parent.parent / "evals" / "datasets" / "slice7_trajectory_20.jsonl"
)


class _FakeRedis:
    #//- giả lập redis có hỗ trợ lua cas để chạy trọn luồng hitl trong bộ eval 20 case
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.data[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def eval(
        self,
        _script: str,
        _numkeys: int,
        key: str,
        expected: str,
        new_value: str,
        _ttl: int,
    ) -> int:
        current = self.data.get(key)
        if current is None:
            return 0
        if current != expected:
            return -1
        self.data[key] = new_value
        return 1


class _ScriptedLLM:
    #//- mock llm đếm số lần gọi để kiểm chứng anti-loop dừng đúng 1 lượt
    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        context: ExecutionContext | None = None,
        feature: str = "chat",
    ) -> LLMResponse:
        resp = self._responses[min(self.calls, len(self._responses) - 1)]
        self.calls += 1
        return resp


def _load_cases() -> list[dict[str, Any]]:
    #//- đọc toàn bộ 20 case trajectory từ file jsonl
    lines = _DATASET_PATH.read_text(encoding="utf-8").strip().splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def test_trajectory_dataset_has_20_cases() -> None:
    #//- đảm bảo dataset nghiệm thu slice 7 có đúng đủ 20 case
    cases = _load_cases()
    assert len(cases) == 20


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _load_cases(), ids=lambda c: c["id"])
async def test_slice7_trajectory_case(case: dict[str, Any]) -> None:
    #//- chạy từng case trong bộ 20 case trajectory qua resolve_target + StateGraph + HITL
    ctx = ExecutionContext(
        project_code="eval_proj",
        tenant_id="loc_01",
        session_id=f"sess_{case['id']}",
        user_id="u_eval",
        staff_id="s_eval",
        is_staff=True,
    )
    if case.get("single_agent"):
        agents = [AgentMetadata(id="sales", name="Sales", tenant_id="loc_01")]
    else:
        agents = [
            AgentMetadata(id="sales", name="Sales", tenant_id="loc_01"),
            AgentMetadata(id="ops", name="Ops", tenant_id="loc_01"),
            AgentMetadata(id="branch_02_agent", name="Other Branch", tenant_id="loc_02"),
        ]
    accessible = [a for a in agents if a.tenant_id in ("default", "loc_01")]
    routing = RoutingDecision(intent=case["intent"], confidence=0.95, matched_layer="regex")  # type: ignore[arg-type]
    resolution = resolve_target(
        accessible_agents=accessible,
        requested_agent_id=case.get("requested_agent_id"),
        routing_decision=routing,
        default_agent_id="sales",
    )
    assert resolution.mode == case["expected_mode"]
    assert resolution.skip_pre_rag is case["expected_skip_pre_rag"]

    rag_calls = 0

    async def fake_rag(_q: str, _c: ExecutionContext) -> str:
        nonlocal rag_calls
        rag_calls += 1
        return "policy snippet"

    fake_redis = _FakeRedis()
    approval_store = RedisApprovalStore(fake_redis)  # type: ignore[arg-type]
    tool_calls_made: list[str] = []

    async def tool_runner(name: str, args: dict[str, Any], _c: ExecutionContext) -> ToolResult:
        tool_calls_made.append(name)
        if case.get("tool_status_code") == 500:
            return ToolResult(
                ok=False,
                tool_name=name,
                error="upstream 500",
                error_kind="upstream_error",
                status_code=500,
            )
        return ToolResult(ok=True, tool_name=name, output={"ok": True, "tool": name})

    tools_by_name: dict[str, ToolContract] = {}
    if case.get("destructive") and case.get("tool_name"):
        tools_by_name[case["tool_name"]] = ToolContract(
            name=case["tool_name"],
            access_level="destructive",
            requires_hitl=True,
        )

    handoff_to = case.get("handoff_to")
    tool_name = case.get("tool_name")
    responses: list[LLMResponse] = []
    if handoff_to:
        responses.append(
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRecord(
                        id="h1",
                        name="handoff_to_agent",
                        arguments={"to_agent": handoff_to, "task": f"run {case['scenario']}"},
                    )
                ],
                model="mock",
            )
        )
        if tool_name:
            responses.append(
                LLMResponse(
                    content="",
                    tool_calls=[ToolCallRecord(id="t1", name=tool_name, arguments={"x": 1})],
                    model="mock",
                )
            )
            responses.append(LLMResponse(content="đã tổng hợp xong", model="mock"))
    else:
        responses.append(LLMResponse(content="trả lời trực tiếp", model="mock"))

    llm = _ScriptedLLM(responses)

    async def direct_runner(_a: AgentMetadata, _s: dict[str, Any], _c: ExecutionContext) -> str:
        return "direct reply"

    async def db_runner(
        agent: AgentMetadata, task: str, _tools: list[str], _c: ExecutionContext
    ) -> StructuredHandoff:
        if case.get("db_status") == "error_500":
            return StructuredHandoff(
                from_agent="supervisor",
                to_agent=agent.id,
                task=task,
                status="error",
                error="upstream http 500",
            )
        return StructuredHandoff(
            from_agent="supervisor",
            to_agent=agent.id,
            task=task,
            status="success",
            result_summary="db worker done",
        )

    graph = build_agent_graph(
        ctx=ctx,
        llm_gateway=llm,  # type: ignore[arg-type]
        accessible_agents=accessible,
        target_resolution=resolution,
        tool_runner=tool_runner,
        direct_agent_runner=direct_runner,  # type: ignore[arg-type]
        db_worker_runner=db_runner,
        knowledge_retriever=fake_rag,
        tools_by_name=tools_by_name,
        approval_store=approval_store,
        trace_id=f"tr_{case['id']}",
    )
    out = await graph.ainvoke(
        {
            "user_message": case["scenario"],
            "routing_decision": routing,
            "target_resolution": resolution,
            "handoffs": [],
        }
    )

    assert (rag_calls == 0) is case["expected_skip_pre_rag"]
    assert out["should_stop"] is True
    assert out["final_reply"]

    expected = case["expected_status"]
    if expected == "completed":
        assert out.get("handoffs") == []
    elif expected in ("success", "error", "denied", "pending_approval"):
        handoffs = out["handoffs"]
        assert len(handoffs) == 1
        assert handoffs[0].status == expected
        if case.get("tool_status_code") == 500 or case.get("db_status") == "error_500":
            assert out["turn_step_count"] == 1
        if expected == "pending_approval":
            assert tool_calls_made == []
    elif expected in ("approved", "rejected"):
        pending = out["pending_approval"]
        assert pending is not None
        assert pending.staff_id == "s_eval"
        assert pending.user_id == "u_eval"
        assert tool_calls_made == []
        resumed = await resolve_hitl_decision(
            ResumeRequest(
                approval_id=pending.approval_id,
                project_code=ctx.project_code,
                tenant_id=ctx.tenant_id,
                session_id=ctx.session_id,
                decision=case["hitl_decision"],
            ),
            approval_store=approval_store,
            tool_runner=tool_runner,
        )
        assert resumed.status == expected
        if expected == "approved":
            assert tool_calls_made == [tool_name]
        else:
            assert tool_calls_made == []
