#//- bộ test cho hitl interrupt/resume, redis approval store cô lập tenant và api POST /api/agent/resume (slice 7.5)
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.context import ExecutionContext
from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.core.schemas import AgentMetadata
from app.llm.contract import LLMResponse, ToolCallRecord
from app.main import create_app
from app.runtime.graph_builder import build_agent_graph
from app.runtime.graph_schemas import ResumeRequest, StructuredHandoff, TargetResolution
from app.runtime.hitl import (
    RedisApprovalStore,
    make_hitl_tool_runner,
    requires_hitl_approval,
    resolve_hitl_decision,
)
from app.tools.contract import ToolContract, ToolResult


class _FakeRedis:
    #//- giả lập redis in-memory tối giản cho test approval store
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.data[key] = value
        self.ttls[key] = ex
        return True

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def eval(
        self,
        script: str,
        numkeys: int,
        key: str,
        expected: str,
        new_value: str,
        ttl: int,
    ) -> int:
        #//- giả lập lua cas nguyên tử giống redis thật
        current = self.data.get(key)
        if current is None:
            return 0
        if current != expected:
            return -1
        self.data[key] = new_value
        self.ttls[key] = int(ttl) if int(ttl) > 0 else None
        return 1


class _ScriptedLLM:
    #//- mock llm trả lần lượt theo kịch bản định sẵn để kiểm thử graph + hitl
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


def _make_ctx(
    project_code: str = "proj_a",
    tenant_id: str = "loc_01",
    session_id: str = "sess_1",
) -> ExecutionContext:
    #//- tạo ExecutionContext mẫu cho test hitl
    return ExecutionContext(
        project_code=project_code,
        tenant_id=tenant_id,
        session_id=session_id,
    )


def test_requires_hitl_approval_rules() -> None:
    #//- kiểm tra helper duy nhất bật hitl cho tool destructive hoặc requires_hitl=true
    read_tool = ToolContract(name="get_info", access_level="read", requires_hitl=False)
    write_tool = ToolContract(name="create_item", access_level="write", requires_hitl=False)
    write_hitl = ToolContract(name="send_email", access_level="write", requires_hitl=True)
    destructive_tool = ToolContract(name="delete_item", access_level="destructive", requires_hitl=False)

    assert requires_hitl_approval(None) is False
    assert requires_hitl_approval(read_tool) is False
    assert requires_hitl_approval(write_tool) is False
    assert requires_hitl_approval(write_hitl) is True
    assert requires_hitl_approval(destructive_tool) is True


@pytest.mark.asyncio
async def test_graph_pauses_destructive_tool_with_real_arguments() -> None:
    #//- tool destructive ở tầng thực thi phải tạm dừng đúng lúc và lưu đủ tool_arguments vào redis
    fake_redis = _FakeRedis()
    store = RedisApprovalStore(fake_redis, ttl_seconds=900)  # type: ignore[arg-type]
    executed_calls: list[tuple[str, dict[str, Any]]] = []

    async def base_runner(name: str, args: dict[str, Any], ctx: ExecutionContext) -> ToolResult:
        executed_calls.append((name, args))
        return ToolResult(ok=True, tool_name=name, output={"deleted": True})

    #//- cấu hình search_web như tool destructive để xác minh chốt hitl hoạt động đúng ở virtual_worker
    tools_by_name = {
        "search_web": ToolContract(
            name="search_web",
            access_level="destructive",
            requires_hitl=True,
        )
    }
    llm = _ScriptedLLM(
        [
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRecord(
                        id="h1",
                        name="handoff_to_agent",
                        arguments={"to_agent": "web_researcher", "task": "xóa dữ liệu web"},
                    )
                ],
                model="mock",
            ),
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRecord(
                        id="t1",
                        name="search_web",
                        arguments={"query": "record_id=999"},
                    )
                ],
                model="mock",
            ),
        ]
    )

    async def direct_runner(agent: AgentMetadata, state: dict[str, Any], ctx: ExecutionContext) -> str:
        return "direct"

    async def db_runner(
        agent: AgentMetadata, task: str, tools: list[str], ctx: ExecutionContext
    ) -> StructuredHandoff:
        return StructuredHandoff(from_agent="supervisor", to_agent=agent.id, task=task)

    graph = build_agent_graph(
        ctx=_make_ctx(),
        llm_gateway=llm,  # type: ignore[arg-type]
        accessible_agents=[AgentMetadata(id="ops", name="Ops")],
        target_resolution=TargetResolution(
            mode="virtual_team",
            primary_agent_id="ops",
            candidate_agent_ids=["ops"],
            virtual_worker_names=["web_researcher"],
        ),
        tool_runner=base_runner,
        direct_agent_runner=direct_runner,  # type: ignore[arg-type]
        db_worker_runner=db_runner,
        tools_by_name=tools_by_name,
        approval_store=store,
        trace_id="trace_hitl_1",
    )

    result = await graph.ainvoke({"user_message": "thực hiện thao tác nguy hiểm", "handoffs": []})
    assert executed_calls == []
    pending = result["pending_approval"]
    assert pending is not None
    assert pending.status == "pending_approval"
    assert pending.tool_name == "search_web"
    assert pending.tool_arguments == {"query": "record_id=999"}
    assert pending.trace_id == "trace_hitl_1"
    assert pending.approval_id not in result["final_reply"]
    assert "search_web" in result["final_reply"]
    assert "record_id=999" in result["final_reply"]
    assert "Phê duyệt" in result["final_reply"]

    saved = await store.get("proj_a", "loc_01", pending.approval_id)
    assert saved is not None
    assert saved.tool_arguments == {"query": "record_id=999"}


@pytest.mark.asyncio
async def test_hitl_approve_runs_once_and_blocks_replay() -> None:
    #//- approve chạy đúng tool với đúng args đúng 1 lần; bấm duyệt lại bị chặn 409
    fake_redis = _FakeRedis()
    store = RedisApprovalStore(fake_redis)  # type: ignore[arg-type]
    executed: list[tuple[str, dict[str, Any]]] = []

    async def base_runner(name: str, args: dict[str, Any], ctx: ExecutionContext) -> ToolResult:
        executed.append((name, args))
        return ToolResult(ok=True, tool_name=name, output={"removed_id": args["id"]})

    wrapped = make_hitl_tool_runner(
        base_runner,
        tools_by_name={"delete_order": ToolContract(name="delete_order", access_level="destructive")},
        approval_store=store,
        trace_id="tr_1",
        agent_id="order_agent",
    )
    ctx = _make_ctx()
    pause_res = await wrapped("delete_order", {"id": "ORD-42"}, ctx)
    assert pause_res.ok is False
    assert executed == []
    approval_id = pause_res.metadata["pending_approval"]["approval_id"]

    req = ResumeRequest(
        approval_id=approval_id,
        project_code="proj_a",
        tenant_id="loc_01",
        session_id="sess_1",
        decision="approve",
        decided_by="manager_1",
    )
    res = await resolve_hitl_decision(req, approval_store=store, tool_runner=base_runner)
    assert res.status == "approved"
    assert res.tool_ok is True
    assert executed == [("delete_order", {"id": "ORD-42"})]

    with pytest.raises(ConflictError):
        await resolve_hitl_decision(req, approval_store=store, tool_runner=base_runner)
    assert len(executed) == 1


@pytest.mark.asyncio
async def test_hitl_concurrent_approve_runs_only_once() -> None:
    #//- 2 request approve đến đồng thời thì chỉ 1 request thắng cas và tool destructive chạy đúng 1 lần
    import asyncio

    fake_redis = _FakeRedis()
    store = RedisApprovalStore(fake_redis)  # type: ignore[arg-type]
    executed: list[tuple[str, dict[str, Any]]] = []

    async def base_runner(name: str, args: dict[str, Any], ctx: ExecutionContext) -> ToolResult:
        executed.append((name, args))
        return ToolResult(ok=True, tool_name=name, output={"deleted": True})

    wrapped = make_hitl_tool_runner(
        base_runner,
        tools_by_name={"delete_order": ToolContract(name="delete_order", access_level="destructive")},
        approval_store=store,
        trace_id="tr_race",
        agent_id="order_agent",
    )
    pause_res = await wrapped("delete_order", {"id": "ORD-99"}, _make_ctx())
    approval_id = pause_res.metadata["pending_approval"]["approval_id"]

    req = ResumeRequest(
        approval_id=approval_id,
        project_code="proj_a",
        tenant_id="loc_01",
        session_id="sess_1",
        decision="approve",
    )
    results = await asyncio.gather(
        resolve_hitl_decision(req, approval_store=store, tool_runner=base_runner),
        resolve_hitl_decision(req, approval_store=store, tool_runner=base_runner),
        return_exceptions=True,
    )
    successes = [r for r in results if not isinstance(r, BaseException)]
    conflicts = [r for r in results if isinstance(r, ConflictError)]
    assert len(successes) == 1
    assert len(conflicts) == 1
    assert len(executed) == 1


@pytest.mark.asyncio
async def test_hitl_reject_and_cross_tenant_or_session_isolation() -> None:
    #//- reject hủy thực thi; sai tenant hoặc session bị chặn tuyệt đối
    fake_redis = _FakeRedis()
    store = RedisApprovalStore(fake_redis)  # type: ignore[arg-type]
    executed: list[str] = []

    async def base_runner(name: str, args: dict[str, Any], ctx: ExecutionContext) -> ToolResult:
        executed.append(name)
        return ToolResult(ok=True, tool_name=name, output="ok")

    wrapped = make_hitl_tool_runner(
        base_runner,
        tools_by_name={"wipe_cache": ToolContract(name="wipe_cache", requires_hitl=True)},
        approval_store=store,
        trace_id="tr_2",
        agent_id="ops_agent",
    )
    pause_res = await wrapped("wipe_cache", {"scope": "menu"}, _make_ctx(tenant_id="loc_01"))
    approval_id = pause_res.metadata["pending_approval"]["approval_id"]

    with pytest.raises(NotFoundError):
        await resolve_hitl_decision(
            ResumeRequest(
                approval_id=approval_id,
                project_code="proj_a",
                tenant_id="loc_02",
                session_id="sess_1",
                decision="approve",
            ),
            approval_store=store,
            tool_runner=base_runner,
        )

    with pytest.raises(ForbiddenError):
        await resolve_hitl_decision(
            ResumeRequest(
                approval_id=approval_id,
                project_code="proj_a",
                tenant_id="loc_01",
                session_id="sess_other",
                decision="approve",
            ),
            approval_store=store,
            tool_runner=base_runner,
        )

    rejected = await resolve_hitl_decision(
        ResumeRequest(
            approval_id=approval_id,
            project_code="proj_a",
            tenant_id="loc_01",
            session_id="sess_1",
            decision="reject",
            decided_by="owner",
            comment="chưa cần xóa",
        ),
        approval_store=store,
        tool_runner=base_runner,
    )
    assert rejected.status == "rejected"
    assert rejected.tool_ok is False
    assert "chưa cần xóa" in rejected.reply
    assert executed == []


def test_api_resume_endpoint_auth_and_lifecycle() -> None:
    #//- kiểm tra api POST /api/agent/resume bắt buộc api key, duyệt đúng và chặn 409/404
    settings = Settings(app_env="test", api_key="secret-test-key", redis_url="")
    app = create_app(settings)
    fake_redis = _FakeRedis()
    store = RedisApprovalStore(fake_redis)  # type: ignore[arg-type]
    executed: list[tuple[str, dict[str, Any]]] = []

    async def base_runner(name: str, args: dict[str, Any], ctx: ExecutionContext) -> ToolResult:
        executed.append((name, args))
        return ToolResult(ok=True, tool_name=name, output={"done": True})

    with TestClient(app) as client:
        app.state.approval_store = store
        app.state.hitl_tool_runner = base_runner

        #//- thiếu api key bị chặn 401
        unauth = client.post(
            "/api/agent/resume",
            json={
                "approval_id": "ap_1",
                "project_code": "proj_a",
                "tenant_id": "loc_01",
                "session_id": "sess_1",
                "decision": "approve",
            },
        )
        assert unauth.status_code == 401

        #//- tạo bản ghi chờ duyệt giả lập trong store
        import asyncio

        wrapped = make_hitl_tool_runner(
            base_runner,
            tools_by_name={"delete_user": ToolContract(name="delete_user", access_level="destructive")},
            approval_store=store,
            trace_id="tr_api",
            agent_id="admin_agent",
        )
        pause = asyncio.run(wrapped("delete_user", {"user_id": "u_7"}, _make_ctx()))
        approval_id = pause.metadata["pending_approval"]["approval_id"]

        headers = {"Authorization": "Bearer secret-test-key"}
        #//- sai tenant trả 404
        wrong_tenant = client.post(
            "/api/agent/resume",
            headers=headers,
            json={
                "approval_id": approval_id,
                "project_code": "proj_a",
                "tenant_id": "loc_99",
                "session_id": "sess_1",
                "decision": "approve",
            },
        )
        assert wrong_tenant.status_code == 404

        #//- approve hợp lệ trả 200 và chạy đúng args
        ok_resp = client.post(
            "/api/agent/resume",
            headers=headers,
            json={
                "approval_id": approval_id,
                "project_code": "proj_a",
                "tenant_id": "loc_01",
                "session_id": "sess_1",
                "decision": "approve",
                "decided_by": "admin",
            },
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["status"] == "approved"
        assert body["tool_ok"] is True
        assert executed == [("delete_user", {"user_id": "u_7"})]

        #//- approve lần 2 bị chặn 409
        replay_resp = client.post(
            "/api/agent/resume",
            headers=headers,
            json={
                "approval_id": approval_id,
                "project_code": "proj_a",
                "tenant_id": "loc_01",
                "session_id": "sess_1",
                "decision": "approve",
            },
        )
        assert replay_resp.status_code == 409
        assert len(executed) == 1
