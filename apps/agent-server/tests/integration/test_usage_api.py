#//- kiểm thử tích hợp ghi nhận usage qua chat/stream và truy vấn GET /api/agent/usage
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.analytics import RedisUsageStore
from app.core.config import Settings
from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, EcosystemResponse
from app.llm.contract import LLMChunk, LLMResponse
from app.main import create_app
from app.observability import InMemoryTraceStore
from app.prompts import PromptBuilder
from app.runtime import ExecutionPipeline


class _FakeUsagePipeline:
    def __init__(self, redis: "_FakeUsageRedis") -> None:
        self._redis = redis
        self._ops: list[tuple[str, tuple[object, ...]]] = []

    async def __aenter__(self) -> "_FakeUsagePipeline":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._ops.clear()

    def sadd(self, key: str, value: str) -> "_FakeUsagePipeline":
        self._ops.append(("sadd", (key, value)))
        return self

    def hincrby(self, key: str, field: str, amount: int = 1) -> "_FakeUsagePipeline":
        self._ops.append(("hincrby", (key, field, amount)))
        return self

    async def execute(self) -> list[int]:
        results: list[int] = []
        for op, args in self._ops:
            if op == "sadd":
                key, value = str(args[0]), str(args[1])
                bucket = self._redis.sets.setdefault(key, set())
                before = len(bucket)
                bucket.add(value)
                results.append(len(bucket) - before)
            elif op == "hincrby":
                key, field, amount = str(args[0]), str(args[1]), int(args[2])  # type: ignore[arg-type]
                h = self._redis.hashes.setdefault(key, {})
                next_val = int(h.get(field, "0")) + amount
                h[field] = str(next_val)
                results.append(next_val)
        self._ops.clear()
        return results


class _FakeUsageRedis:
    #//- giả lập set/hash redis in-memory dùng chung kèm pipeline transaction
    def __init__(self) -> None:
        self.sets: dict[str, set[str]] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    async def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def pipeline(self, transaction: bool = True) -> _FakeUsagePipeline:
        assert transaction is True
        return _FakeUsagePipeline(self)


class _FailingUsageRecorder:
    #//- mô phỏng lỗi redis tạm thời khi ghi usage ở cuối luồng stream
    async def record(
        self,
        ctx: ExecutionContext,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        feature: str = "default",
        date_str: str | None = None,
        cached_tokens: int = 0,
    ) -> None:
        raise RuntimeError("redis temporarily unavailable")


class _FakeRegistry:
    async def get_ecosystem(self, project_code: str, tenant_id: str = "default") -> EcosystemResponse:
        return EcosystemResponse(
            project_code=project_code,
            tenant_id=tenant_id,
            agents=[AgentMetadata(id="support_bot", name="Support", access_level="PUBLIC")],
            tools=[],
            rag_datasets=[],
        )


class _MeteredLLMGateway:
    #//- mock llm gateway trả usage token rõ ràng cho cả invoke lẫn stream chunk cuối
    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        return LLMResponse(
            content="Trả lời sync",
            model="model-sync",
            tier_name="tier1",
            prompt_tokens=12,
            completion_tokens=8,
            total_tokens=20,
            cached_tokens=6,
        )

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]:
        yield LLMChunk(delta="Xin chào", tier_name="tier1", model="model-stream")
        yield LLMChunk(
            delta="",
            tier_name="tier1",
            model="model-stream",
            done=True,
            prompt_tokens=18,
            completion_tokens=12,
            total_tokens=30,
            cached_tokens=9,
        )


def _build_usage_app(usage_recorder: Any = None):
    settings = Settings(app_env="test", api_key="secret-test-key", redis_url=None)
    app = create_app(settings)
    usage_store = usage_recorder if usage_recorder is not None else RedisUsageStore(_FakeUsageRedis())  # type: ignore[arg-type]
    registry = _FakeRegistry()
    llm = _MeteredLLMGateway()
    pipeline = ExecutionPipeline(
        registry=registry,  # type: ignore[arg-type]
        llm_gateway=llm,
        prompt_builder=PromptBuilder(),
        trace_store=InMemoryTraceStore(),
        usage_recorder=usage_store,
    )
    app.state.registry = registry
    app.state.llm_gateway = llm
    app.state.usage_store = usage_store
    app.state.pipeline = pipeline
    return app


def _parse_sse_done(raw_text: str) -> dict[str, Any]:
    for block in raw_text.strip().split("\n\n"):
        lines = block.splitlines()
        if any(line == "event: done" for line in lines):
            for line in lines:
                if line.startswith("data: "):
                    return json.loads(line[6:])
    raise AssertionError("done event not found in SSE response")


@pytest.mark.asyncio
async def test_chat_and_stream_record_usage_and_usage_endpoint_aggregates() -> None:
    #//- chat sync + stream phải trả UsageSummaryDTO đầy đủ và cộng dồn đúng ở GET /api/agent/usage
    app = _build_usage_app()
    headers = {"Authorization": "Bearer secret-test-key"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        unauth = await client.get("/api/agent/usage?project_code=demo")
        assert unauth.status_code == 401

        r_sync = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "loc_01",
                "agent_id": "support_bot",
                "message": "Test sync",
            },
        )
        assert r_sync.status_code == 200
        sync_usage = r_sync.json()["usage"]
        assert sync_usage == {
            "prompt_tokens": 12,
            "completion_tokens": 8,
            "total_tokens": 20,
            "cached_tokens": 6,
            "llm_calls": 1,
            "model_breakdown": {"model-sync": 20},
        }

        r_stream = await client.post(
            "/api/agent/stream",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "loc_02",
                "agent_id": "support_bot",
                "message": "Test stream",
            },
        )
        assert r_stream.status_code == 200
        done_payload = _parse_sse_done(r_stream.text)
        assert done_payload["usage"] == {
            "prompt_tokens": 18,
            "completion_tokens": 12,
            "total_tokens": 30,
            "cached_tokens": 9,
            "llm_calls": 1,
            "model_breakdown": {"model-stream": 30},
        }

        u_loc_01 = await client.get("/api/agent/usage?project_code=demo&tenant_id=loc_01", headers=headers)
        assert u_loc_01.status_code == 200
        assert u_loc_01.json()["total_tokens"] == 20
        assert u_loc_01.json()["cached_tokens"] == 6
        assert u_loc_01.json()["llm_calls"] == 1
        assert u_loc_01.json()["feature_breakdown"] == {"agent:support_bot": 20}

        u_all = await client.get("/api/agent/usage?project_code=demo&tenant_id=all", headers=headers)
        assert u_all.status_code == 200
        body_all = u_all.json()
        assert body_all["total_tokens"] == 50
        assert body_all["cached_tokens"] == 15
        assert body_all["llm_calls"] == 2
        assert body_all["model_breakdown"] == {"model-sync": 20, "model-stream": 30}
        assert set(body_all["tenant_breakdown"].keys()) == {"loc_01", "loc_02"}

        bad_fmt = await client.get("/api/agent/usage?project_code=demo&month=12-2026", headers=headers)
        assert bad_fmt.status_code == 400

        bad_key = await client.get("/api/agent/usage?project_code=demo:bad", headers=headers)
        assert bad_key.status_code == 400


@pytest.mark.asyncio
async def test_sync_and_stream_still_succeed_when_usage_recorder_fails() -> None:
    #//- lỗi ghi usage tạm thời không được biến chat sync thành 500 hay làm mất SSE event done
    app = _build_usage_app(usage_recorder=_FailingUsageRecorder())
    headers = {"Authorization": "Bearer secret-test-key"}

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_sync = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "loc_01",
                "agent_id": "support_bot",
                "message": "Test resilient sync",
            },
        )
        assert r_sync.status_code == 200
        assert r_sync.json()["reply"] == "Trả lời sync"
        assert r_sync.json()["usage"]["total_tokens"] == 20

        r_stream = await client.post(
            "/api/agent/stream",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "loc_01",
                "agent_id": "support_bot",
                "message": "Test resilient stream",
            },
        )
        assert r_stream.status_code == 200
        assert "event: error" not in r_stream.text
        done_payload = _parse_sse_done(r_stream.text)
        assert done_payload["reply"] == "Xin chào"
        assert done_payload["usage"]["total_tokens"] == 30
