#//- kiểm thử tích hợp api feedback (POST/GET /api/agent/feedback và GET /api/agent/feedback/export)
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, EcosystemResponse
from app.feedback import RedisFeedbackStore, RedisTraceSnapshotStore
from app.llm.contract import LLMChunk, LLMResponse
from app.main import create_app
from app.observability import InMemoryTraceStore
from app.prompts import PromptBuilder
from app.runtime import ExecutionPipeline


class _FakePipeline:
    def __init__(self, redis: "_FakeRedis") -> None:
        self._redis = redis
        self._ops: list[tuple[str, tuple[Any, ...]]] = []

    async def __aenter__(self) -> "_FakePipeline":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._ops.clear()

    def set(self, key: str, value: str, ex: int | None = None) -> "_FakePipeline":
        self._ops.append(("set", (key, value, ex)))
        return self

    def zadd(self, key: str, mapping: dict[str, float]) -> "_FakePipeline":
        self._ops.append(("zadd", (key, mapping)))
        return self

    async def execute(self) -> list[int]:
        for op, args in self._ops:
            if op == "set":
                await self._redis.set(args[0], args[1], ex=args[2])
            elif op == "zadd":
                await self._redis.zadd(args[0], args[1])
        self._ops.clear()
        return []


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.zsets: dict[str, dict[str, float]] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        _ = ex
        self.kv[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        bucket = self.zsets.setdefault(key, {})
        for member, score in mapping.items():
            bucket[member] = float(score)
        return len(mapping)

    async def zrevrange(self, key: str, start: int, end: int) -> list[str]:
        bucket = self.zsets.get(key, {})
        ordered = [m for m, _ in sorted(bucket.items(), key=lambda item: item[1], reverse=True)]
        if end == -1:
            return ordered[start:]
        return ordered[start : end + 1]

    async def zrem(self, key: str, *members: str) -> int:
        bucket = self.zsets.get(key, {})
        removed = 0
        for member in members:
            if member in bucket:
                del bucket[member]
                removed += 1
        return removed

    def pipeline(self, transaction: bool = True) -> _FakePipeline:
        assert transaction is True
        return _FakePipeline(self)


class _FakeRegistry:
    async def get_ecosystem(self, project_code: str, tenant_id: str) -> EcosystemResponse:
        return EcosystemResponse(
            project_code=project_code,
            tenant_id=tenant_id,
            agents=[
                AgentMetadata(
                    id="agent_demo",
                    name="Demo Agent",
                    description="agent demo",
                    system_prompt="bạn là trợ lý demo",
                    access_level="PUBLIC",
                    tool_ids=[],
                )
            ],
            tools=[],
            rag_datasets=[],
        )


class _FakeGateway:
    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        _ = (messages, tools, context, feature)
        return LLMResponse(content="Phản hồi mẫu từ hệ thống", model="demo-llm", tier_name="tier1", total_tokens=12)

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]:
        _ = (messages, tools, context, feature)
        yield LLMChunk(delta="Phản hồi stream", model="demo-llm", tier_name="tier1", total_tokens=10)


def _build_test_app() -> tuple[Any, str]:
    api_key = "test-api-key-6b"
    settings = Settings(api_key=api_key, redis_url="")
    app = create_app(settings=settings)
    redis = _FakeRedis()
    snapshot_store = RedisTraceSnapshotStore(redis)  # type: ignore[arg-type]
    feedback_store = RedisFeedbackStore(redis, snapshot_store=snapshot_store)  # type: ignore[arg-type]
    app.state.trace_snapshot_store = snapshot_store
    app.state.feedback_store = feedback_store
    app.state.pipeline = ExecutionPipeline(
        registry=_FakeRegistry(),  # type: ignore[arg-type]
        llm_gateway=_FakeGateway(),
        prompt_builder=PromptBuilder(default_timezone="UTC"),
        trace_store=InMemoryTraceStore(),
        trace_snapshot_store=snapshot_store,
    )
    return app, api_key


@pytest.mark.asyncio
async def test_feedback_api_requires_auth() -> None:
    app, _ = _build_test_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get("/api/agent/feedback", params={"project_code": "demo"})
        assert res.status_code == 401


@pytest.mark.asyncio
async def test_feedback_api_end_to_end_csat_and_export() -> None:
    app, api_key = _build_test_app()
    headers = {"Authorization": f"Bearer {api_key}"}
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        #//- chat lượt 1 (tenant default)
        chat1 = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={"project_code": "demo", "tenant_id": "default", "session_id": "s1", "message": "2 + 3 bằng mấy?"},
        )
        assert chat1.status_code == 200
        trace1 = chat1.json()["trace_id"]

        #//- chat lượt 2 (tenant default)
        chat2 = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={"project_code": "demo", "tenant_id": "default", "session_id": "s2", "message": "Xin chào"},
        )
        assert chat2.status_code == 200
        trace2 = chat2.json()["trace_id"]

        #//- gửi feedback down có corrected_answer cho lượt 1
        fb1 = await client.post(
            "/api/agent/feedback",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "default",
                "trace_id": trace1,
                "rating": "down",
                "reason": "Trả lời chưa đúng số",
                "corrected_answer": "Kết quả là 5.",
                "tags": ["math"],
            },
        )
        assert fb1.status_code == 201
        fb1_data = fb1.json()
        assert fb1_data["snapshot_found"] is True
        assert fb1_data["query"] == "2 + 3 bằng mấy?"
        assert fb1_data["original_answer"] == "Phản hồi mẫu từ hệ thống"
        assert fb1_data["intent"] == "MATH"

        #//- gửi feedback up cho lượt 2
        fb2 = await client.post(
            "/api/agent/feedback",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "default",
                "trace_id": trace2,
                "rating": "up",
            },
        )
        assert fb2.status_code == 201

        #//- kiểm tra danh sách + csat + bộ lọc
        list_res = await client.get(
            "/api/agent/feedback",
            headers=headers,
            params={"project_code": "demo", "tenant_id": "default"},
        )
        assert list_res.status_code == 200
        list_data = list_res.json()
        assert list_data["total"] == 2
        assert list_data["csat"]["up_count"] == 1
        assert list_data["csat"]["down_count"] == 1
        assert list_data["csat"]["with_correction_count"] == 1
        assert list_data["csat"]["csat_score"] == 0.5

        only_corr = await client.get(
            "/api/agent/feedback",
            headers=headers,
            params={"project_code": "demo", "tenant_id": "default", "has_correction": "true"},
        )
        assert only_corr.status_code == 200
        assert only_corr.json()["total"] == 1

        #//- kiểm tra export jsonl
        export_jsonl = await client.get(
            "/api/agent/feedback/export",
            headers=headers,
            params={"project_code": "demo", "tenant_id": "default", "format": "jsonl"},
        )
        assert export_jsonl.status_code == 200
        assert "application/x-ndjson" in export_jsonl.headers["content-type"]
        rows = [json.loads(line) for line in export_jsonl.text.strip().splitlines()]
        assert len(rows) == 2
        by_trace = {row["trace_id"]: row for row in rows}
        assert by_trace[trace1]["expected_answer"] == "Kết quả là 5."
        assert by_trace[trace1]["expected_intent"] == "MATH"
        assert by_trace[trace2]["expected_answer"] == "Phản hồi mẫu từ hệ thống"

        #//- kiểm tra export json
        export_json = await client.get(
            "/api/agent/feedback/export",
            headers=headers,
            params={"project_code": "demo", "tenant_id": "default", "format": "json", "only_with_correction": "true"},
        )
        assert export_json.status_code == 200
        json_rows = export_json.json()
        assert len(json_rows) == 1
        assert json_rows[0]["trace_id"] == trace1

        #//- kiểm tra cô lập tenant: loc_01 không thấy dữ liệu của default
        other_tenant = await client.get(
            "/api/agent/feedback",
            headers=headers,
            params={"project_code": "demo", "tenant_id": "loc_01"},
        )
        assert other_tenant.status_code == 200
        assert other_tenant.json()["total"] == 0


@pytest.mark.asyncio
async def test_feedback_api_fails_fast_when_unconfigured() -> None:
    api_key = "test-api-key-6b"
    app = create_app(settings=Settings(api_key=api_key, redis_url=""))
    app.state.feedback_store = None
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.get(
            "/api/agent/feedback",
            headers={"Authorization": f"Bearer {api_key}"},
            params={"project_code": "demo"},
        )
        assert res.status_code == 500
        assert res.json()["error"] == "config_error"
