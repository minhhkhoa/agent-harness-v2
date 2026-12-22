#//- kiểm thử tích hợp checkpointer với /api/agent/chat, /api/agent/stream và /v1/chat/completions
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from redis.exceptions import WatchError

from app.core.config import Settings
from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, EcosystemResponse
from app.llm.contract import LLMChunk, LLMResponse
from app.main import create_app
from app.memory import RedisShortTermMemory
from app.observability import InMemoryTraceStore
from app.prompts import PromptBuilder
from app.runtime import ExecutionPipeline


class _FakePipeline:
    def __init__(self, redis: "_FakeRedis") -> None:
        self._redis = redis
        self._watched: dict[str, int] = {}
        self._commands: list[tuple[str, str]] = []

    async def __aenter__(self) -> "_FakePipeline":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._watched.clear()
        self._commands.clear()

    async def watch(self, key: str) -> bool:
        self._watched[key] = self._redis.versions.get(key, 0)
        return True

    async def unwatch(self) -> bool:
        self._watched.clear()
        return True

    async def get(self, key: str) -> str | None:
        return self._redis.data.get(key)

    def multi(self) -> None:
        self._commands.clear()

    def set(self, key: str, value: str, ex: int | None = None) -> "_FakePipeline":
        self._commands.append((key, value))
        return self

    async def execute(self) -> list[bool]:
        for key, version in self._watched.items():
            if self._redis.versions.get(key, 0) != version:
                raise WatchError("watched key modified")
        for key, value in self._commands:
            self._redis.data[key] = value
            self._redis.versions[key] = self._redis.versions.get(key, 0) + 1
        return [True] * len(self._commands)


class _FakeRedis:
    #//- giả lập redis lưu dữ liệu bền vững giữa các lần tạo pipeline mới kèm watch/multi/exec
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.versions: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.data[key] = value
        self.versions[key] = self.versions.get(key, 0) + 1
        return True

    def pipeline(self, transaction: bool = True) -> _FakePipeline:
        assert transaction is True
        return _FakePipeline(self)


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
        non_time_msgs = [
            (m["role"], m["content"])
            for m in llm2.calls[-1][1:]
            if not (m["role"] == "system" and m["content"].startswith("<current_time>"))
        ]
        assert non_time_msgs == [
            ("user", "Tên anh là Minh"),
            ("assistant", "Đã nhận: Tên anh là Minh"),
            ("user", "Tên anh là gì?"),
        ]
        assert llm2.calls[-1][-2]["role"] == "system"
        assert llm2.calls[-1][-2]["content"].startswith("<current_time>")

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
        r3_non_time = [
            (m["role"], m["content"])
            for m in llm2.calls[-1][1:]
            if not (m["role"] == "system" and m["content"].startswith("<current_time>"))
        ]
        assert r3_non_time == [
            ("user", "Xin chào chi nhánh 2"),
        ]
        assert llm2.calls[-1][-2]["role"] == "system"
        assert llm2.calls[-1][-2]["content"].startswith("<current_time>")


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
        sent = [
            (m["role"], m["content"])
            for m in llm.calls[-1][1:]
            if not (m["role"] == "system" and m["content"].startswith("<current_time>"))
        ]
        assert sent == [
            ("user", "Chào từ stream"),
            ("assistant", "Stream nhận: Chào từ stream"),
            ("user", "Câu tiếp theo"),
        ]
        assert llm.calls[-1][-2]["role"] == "system"
        assert llm.calls[-1][-2]["content"].startswith("<current_time>")
