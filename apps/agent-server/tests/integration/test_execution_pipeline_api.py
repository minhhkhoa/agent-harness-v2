#//- kiểm thử tích hợp cho execution pipeline và đủ 3 api adapter (chat, stream, openai-compat)
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, EcosystemResponse, RolePolicy, ToolMetadata
from app.llm.contract import LLMChunk, LLMResponse
from app.main import create_app
from app.observability import InMemoryTraceStore
from app.prompts import PromptBuilder
from app.runtime import ExecutionPipeline


class _FakeRegistry:
    #//- registry giả lập trong bộ nhớ có cô lập tenant giống quy tắc sản xuất
    def __init__(self, ecosystems: dict[tuple[str, str], EcosystemResponse]) -> None:
        self._ecosystems = ecosystems

    async def get_ecosystem(self, project_code: str, tenant_id: str = "default") -> EcosystemResponse:
        if (project_code, tenant_id) in self._ecosystems:
            return self._ecosystems[(project_code, tenant_id)]
        return EcosystemResponse(
            project_code=project_code,
            tenant_id=tenant_id,
            agents=[],
            tools=[],
            rag_datasets=[],
        )


class _FakeLLMGateway:
    #//- mock llm gateway trả cả response sync lẫn chunk stream có thẻ <think> bị cắt ngang
    def __init__(self) -> None:
        self.last_messages: list[dict[str, Any]] = []
        self.stream_chunks: list[str] = [
            "Xin ",
            "chào <th",
            "ink>suy luận bí mật</thi",
            "nk>anh! **Hôm nay** ",
            "em hỗ trợ gì ạ.",
        ]

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        self.last_messages = messages
        return LLMResponse(
            content="<think>phân tích ẩn</think>Kết quả đã xử lý xong.",
            model="mock-model-v1",
            tier_name="tier1",
            prompt_tokens=10,
            completion_tokens=6,
            total_tokens=16,
        )

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]:
        self.last_messages = messages
        for part in self.stream_chunks:
            yield LLMChunk(delta=part, tier_name="tier1", model="mock-model-v1")
        yield LLMChunk(done=True, tier_name="tier1", model="mock-model-v1")


class _AlwaysHasHistoryChecker:
    #//- giả lập session đã tồn tại lịch sử để test dedup trên /v1/chat/completions
    async def has_history(self, ctx: ExecutionContext) -> bool:
        return True


def _build_test_app():
    #//- dựng ứng dụng fastapi với settings, fake registry, fake llm gateway và trace store riêng
    settings = Settings(app_env="test", api_key="secret-test-key", redis_url=None)
    app = create_app(settings)

    public_agent = AgentMetadata(
        id="public_bot",
        name="Trợ lý Công khai",
        system_prompt="Trả lời ngắn gọn.",
        access_level="PUBLIC",
    )
    admin_agent = AgentMetadata(
        id="admin_bot",
        name="Trợ lý Quản trị",
        system_prompt="Chỉ phục vụ admin.",
        access_level="ADMIN",
    )
    branch_agent = AgentMetadata(
        id="branch_01_bot",
        name="Trợ lý Chi nhánh 01",
        tenant_id="loc_01",
        access_level="PUBLIC",
    )
    policy = RolePolicy(admin_roles=["super_admin"], internal_roles=["staff"])
    tool = ToolMetadata(id="sample_tool", name="Công cụ mẫu", description="Mô tả mẫu")

    fake_registry = _FakeRegistry(
        {
            ("demo", "default"): EcosystemResponse(
                project_code="demo",
                tenant_id="default",
                agents=[public_agent, admin_agent],
                tools=[tool],
                rag_datasets=[],
                role_policy=policy,
            ),
            ("demo", "loc_01"): EcosystemResponse(
                project_code="demo",
                tenant_id="loc_01",
                agents=[public_agent, branch_agent],
                tools=[tool],
                rag_datasets=[],
                role_policy=policy,
            ),
        }
    )
    fake_llm = _FakeLLMGateway()
    trace_store = InMemoryTraceStore(max_records=50)
    pipeline = ExecutionPipeline(
        registry=fake_registry,  # type: ignore[arg-type]
        llm_gateway=fake_llm,
        prompt_builder=PromptBuilder(),
        trace_store=trace_store,
    )
    app.state.registry = fake_registry
    app.state.llm_gateway = fake_llm
    app.state.trace_store = trace_store
    app.state.pipeline = pipeline
    return app, fake_llm, trace_store


def _parse_sse(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    #//- tách chuỗi sse dạng event/data để assertion chính xác
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_line = ""
        for line in block.splitlines():
            if line.startswith("event: "):
                event_name = line[7:].strip()
            elif line.startswith("data: "):
                data_line = line[6:].strip()
        if data_line:
            events.append((event_name, json.loads(data_line)))
    return events


@pytest.mark.asyncio
async def test_chat_sync_filters_thinking_and_records_trace() -> None:
    #//- gọi /api/agent/chat phải lọc <think>, trả usage và ghi trace vào InMemoryTraceStore
    app, fake_llm, trace_store = _build_test_app()
    headers = {"Authorization": "Bearer secret-test-key"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "default",
                "agent_id": "public_bot",
                "message": "Chào bạn",
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["reply"] == "Kết quả đã xử lý xong."
    assert "<think>" not in body["reply"]
    assert body["agent_id"] == "public_bot"
    assert body["usage"]["total_tokens"] == 16
    assert len(body["steps"]) == 4
    assert [step["name"] for step in body["steps"]] == [
        "resolve_agent",
        "intent_routing",
        "build_prompt",
        "llm_invoke",
    ]
    assert fake_llm.last_messages[0]["role"] == "system"
    assert "<agent_instructions>" in fake_llm.last_messages[0]["content"]

    trace = trace_store.get_by_trace_id(body["trace_id"])
    assert trace is not None
    assert trace.status == "completed"
    assert trace.mode == "sync"


@pytest.mark.asyncio
async def test_chat_stream_filters_split_thinking_and_voice_mode_cleans_markdown() -> None:
    #//- sse stream phải lọc sạch <think> bị cắt ngang và chế độ voice bỏ markdown không dính chữ
    app, _fake_llm, trace_store = _build_test_app()
    headers = {"x-api-key": "secret-test-key"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/agent/stream",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "default",
                "agent_id": "public_bot",
                "channel": "voice",
                "message": "Alo",
            },
        )

    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    assert events[0][0] == "meta"
    assert events[-1][0] == "done"

    deltas = "".join(data["delta"] for name, data in events if name == "delta")
    assert "suy luận bí mật" not in deltas
    assert "<think>" not in deltas
    assert "**" not in deltas
    assert "Hôm nay em hỗ trợ gì ạ." in deltas
    assert trace_store.get_by_trace_id(events[0][1]["trace_id"]) is not None


@pytest.mark.asyncio
async def test_auth_rbac_and_missing_project_isolation() -> None:
    #//- kiểm tra 401 thiếu key, 403 sai quyền rbac và 404 thiếu project (không fallback chéo)
    app, _fake_llm, trace_store = _build_test_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        unauth = await client.post(
            "/api/agent/chat",
            json={"project_code": "demo", "message": "Hi"},
        )
        assert unauth.status_code == 401

        headers = {"Authorization": "Bearer secret-test-key"}
        forbidden = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={"project_code": "demo", "agent_id": "admin_bot", "role_code": "guest", "message": "Hi"},
        )
        assert forbidden.status_code == 403

        missing_project = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={"project_code": "other_project", "message": "Hi"},
        )
        assert missing_project.status_code == 404

    recent = trace_store.list_recent()
    assert any(r.status == "forbidden" for r in recent)


@pytest.mark.asyncio
async def test_stream_records_trace_on_early_forbidden_error() -> None:
    #//- run_stream bị chặn rbac trước lúc phát event meta vẫn phải ghi trace status=forbidden
    app, _fake_llm, trace_store = _build_test_app()
    headers = {"Authorization": "Bearer secret-test-key"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/agent/stream",
            headers=headers,
            json={"project_code": "demo", "agent_id": "admin_bot", "role_code": "guest", "message": "Hi"},
        )
        assert resp.status_code == 403

    traces = trace_store.list_recent()
    assert any(t.mode == "stream" and t.status == "forbidden" for t in traces)


@pytest.mark.asyncio
async def test_openai_compat_rejects_system_only_messages_with_400() -> None:
    #//- gửi messages chỉ gồm role system khi chưa có lịch sử phải trả 400 thay vì IndexError 500
    app, _fake_llm, _trace_store = _build_test_app()
    headers = {"Authorization": "Bearer secret-test-key"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "public_bot",
                "project_code": "demo",
                "tenant_id": "default",
                "messages": [{"role": "system", "content": "only system"}],
            },
        )
    assert resp.status_code == 400
    assert resp.json()["error"] == "bad_request"


@pytest.mark.asyncio
async def test_openai_models_and_chat_completions_sync_stream_and_dedup() -> None:
    #//- kiểm tra /v1/models lọc đúng rbac và /v1/chat/completions chạy cả sync, stream và dedup
    app, fake_llm, _trace_store = _build_test_app()
    app.state.history_checker = _AlwaysHasHistoryChecker()
    headers = {"Authorization": "Bearer secret-test-key"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        models_default = await client.get(
            "/v1/models?project_code=demo&tenant_id=default&role_code=guest",
            headers=headers,
        )
        assert models_default.status_code == 200
        assert [m["id"] for m in models_default.json()["data"]] == ["public_bot"]

        models_loc = await client.get(
            "/v1/models?project_code=demo&tenant_id=loc_01&role_code=guest",
            headers=headers,
        )
        assert models_loc.status_code == 200
        assert {m["id"] for m in models_loc.json()["data"]} == {"public_bot", "branch_01_bot"}

        sync_resp = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "public_bot",
                "project_code": "demo",
                "tenant_id": "default",
                "messages": [
                    {"role": "user", "content": "Lượt cũ"},
                    {"role": "assistant", "content": "Trả lời cũ"},
                    {"role": "user", "content": "Lượt mới"},
                ],
            },
        )
        assert sync_resp.status_code == 200
        sync_body = sync_resp.json()
        assert sync_body["object"] == "chat.completion"
        assert sync_body["choices"][0]["message"]["content"] == "Kết quả đã xử lý xong."
        #//- dedup phải cắt bỏ "Lượt cũ" và chỉ gửi "Lượt mới" kèm system prompt tĩnh và <current_time>
        sent_roles = [m["role"] for m in fake_llm.last_messages]
        assert sent_roles == ["system", "system", "user"]
        assert "<current_time>" in fake_llm.last_messages[1]["content"]
        assert fake_llm.last_messages[-1]["content"] == "Lượt mới"

        stream_resp = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "public_bot",
                "project_code": "demo",
                "tenant_id": "default",
                "stream": True,
                "messages": [{"role": "user", "content": "Stream test"}],
            },
        )
        assert stream_resp.status_code == 200
        assert "data: [DONE]" in stream_resp.text
        assert "suy luận bí mật" not in stream_resp.text
        assert "chat.completion.chunk" in stream_resp.text


@pytest.mark.asyncio
async def test_pipeline_inherits_builtin_tools_without_redis_registration() -> None:
    #//- agent không khai báo builtin tool trong redis vẫn phải tự thừa hưởng 6 tool mặc định khi định tuyến
    app, _fake_llm, _trace_store = _build_test_app()
    headers = {"Authorization": "Bearer secret-test-key"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "default",
                "agent_id": "public_bot",
                "message": "Tính giúp mình 1500 * 2 + 500",
            },
        )

    assert resp.status_code == 200
    steps = {step["name"]: step for step in resp.json()["steps"]}
    routing_meta = steps["intent_routing"]["metadata"]
    assert routing_meta["intent"] == "MATH"
    assert "calculate_math" in routing_meta["selected_tools"]
    assert {
        "calculate_math",
        "get_current_time",
        "calculate_relative_date",
        "search_web",
        "fetch_web_page",
        "analyze_image",
    }.issubset(set(routing_meta["allowed_tools"]))
