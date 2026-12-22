#//- kiểm thử tích hợp checkpointer với /api/agent/chat, /api/agent/stream và /v1/chat/completions
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, EcosystemResponse
from app.llm.contract import LLMChunk, LLMResponse
from app.main import create_app
from app.memory import RedisShortTermMemory
from app.observability import InMemoryTraceStore
from app.prompts import PromptBuilder
from app.runtime import ExecutionPipeline


class _FakeRedis:
    #//- giả lập redis lưu dữ liệu bền vững giữa các lần tạo pipeline mới
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.data[key] = value
        return True


class _FakeRegistry:
    #//- registry giả lập trả agent public cho project demo
    async def get_ecosystem(self, project_code: str, tenant_id: str = "default") -> EcosystemResponse:
        return EcosystemResponse(
            project_code=project_code,
            tenant_id=tenant_id,
            agents=[AgentMetadata(id="bot", name="Bot", access_level="PUBLIC")],
            tools=[],
            rag_datasets=[],
        )


class _EchoLLMGateway:
    #//- ghi lại toàn bộ messages gửi vào llm để xác minh ngữ cảnh ngắn hạn và dedup
    def __init__(self) -> None:
        self.calls: list[list[dict[str, Any]]] = []

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        self.calls.append(messages)
        user_text = messages[-1]["content"]
        return LLMResponse(
            content=f"Đã nhận: {user_text}",
            model="mock-v1",
            tier_name="tier1",
            prompt_tokens=5,
            completion_tokens=5,
            total_tokens=10,
        )

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]:
        self.calls.append(messages)
        user_text = messages[-1]["content"]
        yield LLMChunk(delta=f"Stream nhận: {user_text}", tier_name="tier1", model="mock-v1")
        yield LLMChunk(done=True, tier_name="tier1", model="mock-v1")


def _mount_app(redis_store: _FakeRedis):
    #//- tạo app và pipeline mới nhưng trỏ chung vào cùng redis_store để mô phỏng restart server
    settings = Settings(app_env="test", api_key="secret-test-key", redis_url=None)
    app = create_app(settings)
    registry = _FakeRegistry()
    llm = _EchoLLMGateway()
    memory = RedisShortTermMemory(redis_store, max_history_messages=60)  # type: ignore[arg-type]
    pipeline = ExecutionPipeline(
        registry=registry,  # type: ignore[arg-type]
        llm_gateway=llm,
        prompt_builder=PromptBuilder(),
        trace_store=InMemoryTraceStore(),
        memory_provider=memory,
    )
    app.state.registry = registry
    app.state.llm_gateway = llm
    app.state.memory = memory
    app.state.history_checker = memory
    app.state.pipeline = pipeline
    return app, llm


@pytest.mark.asyncio
async def test_chat_remembers_context_across_pipeline_restart_and_isolates_tenant() -> None:
    #//- lượt 2 sau khi dựng lại app/pipeline vẫn nhớ lượt 1; đổi tenant_id giữ session_id không thấy lịch sử cũ
    redis_store = _FakeRedis()
    headers = {"Authorization": "Bearer secret-test-key"}

    app1, _llm1 = _mount_app(redis_store)
    async with AsyncClient(transport=ASGITransport(app=app1), base_url="http://test") as client:
        r1 = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "loc_01",
                "session_id": "sess_restart",
                "agent_id": "bot",
                "message": "Tên anh là Minh",
            },
        )
        assert r1.status_code == 200

    #//- mô phỏng restart: tạo app và pipeline hoàn toàn mới trên cùng redis_store
    app2, llm2 = _mount_app(redis_store)
    async with AsyncClient(transport=ASGITransport(app=app2), base_url="http://test") as client:
        r2 = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "loc_01",
                "session_id": "sess_restart",
                "agent_id": "bot",
                "message": "Tên anh là gì?",
            },
        )
        assert r2.status_code == 200
        #//- gọi lại cùng tenant phải nạp lại lượt 1 vào prompt gửi llm
        roles_and_content = [(m["role"], m["content"]) for m in llm2.calls[-1][1:]]
        assert roles_and_content == [
            ("user", "Tên anh là Minh"),
            ("assistant", "Đã nhận: Tên anh là Minh"),
            ("user", "Tên anh là gì?"),
        ]

        #//- cùng session_id nhưng khác tenant_id không được đọc chéo lịch sử của loc_01
        r3 = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "loc_02",
                "session_id": "sess_restart",
                "agent_id": "bot",
                "message": "Xin chào chi nhánh 2",
            },
        )
        assert r3.status_code == 200
        assert [(m["role"], m["content"]) for m in llm2.calls[-1][1:]] == [
            ("user", "Xin chào chi nhánh 2"),
        ]


@pytest.mark.asyncio
async def test_stream_and_openai_compat_share_memory_without_duplication() -> None:
    #//- stream lưu lịch sử vào redis; lần gọi openai tiếp theo gửi full messages[] không bị nhân đôi
    redis_store = _FakeRedis()
    headers = {"Authorization": "Bearer secret-test-key"}
    app, llm = _mount_app(redis_store)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        s1 = await client.post(
            "/api/agent/stream",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "default",
                "session_id": "sess_oai",
                "agent_id": "bot",
                "message": "Chào từ stream",
            },
        )
        assert s1.status_code == 200

        o2 = await client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "bot",
                "project_code": "demo",
                "tenant_id": "default",
                "session_id": "sess_oai",
                "messages": [
                    {"role": "user", "content": "Chào từ stream"},
                    {"role": "assistant", "content": "Stream nhận: Chào từ stream"},
                    {"role": "user", "content": "Câu tiếp theo"},
                ],
            },
        )
        assert o2.status_code == 200
        sent = [(m["role"], m["content"]) for m in llm.calls[-1][1:]]
        assert sent == [
            ("user", "Chào từ stream"),
            ("assistant", "Stream nhận: Chào từ stream"),
            ("user", "Câu tiếp theo"),
        ]
