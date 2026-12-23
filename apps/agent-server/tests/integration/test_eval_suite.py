#//- kiểm thử tích hợp eval suite v1 và luồng nghiệm thu slice 6 (feedback -> export jsonl -> python -m evals.run)
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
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
from evals import (
    EvalCase,
    EvalThresholds,
    LLMAsJudge,
    compute_tool_precision_recall_f1,
    run_eval_suite,
)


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
        _ = transaction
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
                    description="demo",
                    system_prompt="bạn là trợ lý demo",
                    access_level="PUBLIC",
                    tool_ids=[],
                )
            ],
            tools=[],
            rag_datasets=[],
        )


class _FakeChatGateway:
    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        _ = (messages, tools, context, feature)
        return LLMResponse(content="Kết quả là 4", model="demo-llm", tier_name="tier1", total_tokens=10)

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]:
        _ = (messages, tools, context, feature)
        yield LLMChunk(delta="ok", model="demo-llm", tier_name="tier1", total_tokens=5)


class _FakeJudgeGateway:
    #//- giả lập llm judge trả json bọc markdown code fence
    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        _ = (messages, tools, context, feature)
        return LLMResponse(
            content='```json\n{"score": 0.9, "reason": "đúng ý chính"}\n```',
            model="judge-llm",
            tier_name="tier1",
            total_tokens=20,
        )

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]:
        _ = (messages, tools, context, feature)
        yield LLMChunk(delta="")


def test_tool_precision_recall_f1_edge_cases() -> None:
    assert compute_tool_precision_recall_f1([], []) == (1.0, 1.0, 1.0)
    assert compute_tool_precision_recall_f1([], ["calculate_math"]) == (0.0, 1.0, 0.0)
    assert compute_tool_precision_recall_f1(["search_rag"], []) == (1.0, 0.0, 0.0)
    assert compute_tool_precision_recall_f1(["a", "b"], ["a", "c"]) == (0.5, 0.5, 0.5)


@pytest.mark.asyncio
async def test_eval_suite_with_llm_as_judge() -> None:
    judge = LLMAsJudge(_FakeJudgeGateway(), pass_threshold=0.7)
    cases = [
        EvalCase(
            id="c1",
            project_code="demo",
            tenant_id="default",
            query="2 + 3 bằng mấy?",
            expected_intent="MATH",
            expected_tools=["calculate_math"],
            expected_answer="Kết quả là 5",
            actual_answer="Bằng 5 ạ",
            hop_count=1,
        )
    ]
    report = await run_eval_suite(
        cases,
        judge=judge,
        thresholds=EvalThresholds(min_routing_accuracy=1.0, min_tool_f1=0.5, min_answer_score=0.7),
    )
    assert report.overall_passed is True
    assert report.summary.routing_accuracy == 1.0
    assert report.summary.avg_answer_score == 0.9
    assert report.summary.avg_hop_count == 1.0


@pytest.mark.asyncio
async def test_slice6_acceptance_feedback_export_to_cli_eval(tmp_path: Path) -> None:
    api_key = "test-api-key-6c"
    app = create_app(settings=Settings(api_key=api_key, redis_url=""))
    redis = _FakeRedis()
    snapshot_store = RedisTraceSnapshotStore(redis)  # type: ignore[arg-type]
    feedback_store = RedisFeedbackStore(redis, snapshot_store=snapshot_store)  # type: ignore[arg-type]
    app.state.trace_snapshot_store = snapshot_store
    app.state.feedback_store = feedback_store
    app.state.pipeline = ExecutionPipeline(
        registry=_FakeRegistry(),  # type: ignore[arg-type]
        llm_gateway=_FakeChatGateway(),
        prompt_builder=PromptBuilder(default_timezone="UTC"),
        trace_store=InMemoryTraceStore(),
        trace_snapshot_store=snapshot_store,
    )

    headers = {"Authorization": f"Bearer {api_key}"}
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        chat_res = await client.post(
            "/api/agent/chat",
            headers=headers,
            json={"project_code": "demo", "tenant_id": "default", "session_id": "s1", "message": "2 + 3 bằng mấy?"},
        )
        assert chat_res.status_code == 200
        trace_id = chat_res.json()["trace_id"]

        fb_res = await client.post(
            "/api/agent/feedback",
            headers=headers,
            json={
                "project_code": "demo",
                "tenant_id": "default",
                "trace_id": trace_id,
                "rating": "down",
                "reason": "sai phép cộng",
                "corrected_answer": "Kết quả là 5",
            },
        )
        assert fb_res.status_code == 201

        export_res = await client.get(
            "/api/agent/feedback/export",
            headers=headers,
            params={"project_code": "demo", "tenant_id": "default", "format": "jsonl"},
        )
        assert export_res.status_code == 200

    dataset_file = tmp_path / "golden.jsonl"
    dataset_file.write_text(export_res.text, encoding="utf-8")

    #//- chạy đúng lệnh nghiệm thu python -m evals.run từ thư mục apps/agent-server
    server_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [sys.executable, "-m", "evals.run", "--dataset", str(dataset_file)],
        cwd=str(server_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "SUMMARY [PASS]" in proc.stdout
    assert "MATH->MATH" in proc.stdout

    #//- kiểm tra cli trả exit code 1 và FAIL khi câu hỏi bị gán sai expected_intent
    bad_file = tmp_path / "bad.jsonl"
    bad_file.write_text(
        '{"id":"bad_01","project_code":"demo","tenant_id":"default","query":"2 + 3 bằng mấy?","expected_intent":"CHITCHAT"}\n',
        encoding="utf-8",
    )
    bad_proc = subprocess.run(
        [sys.executable, "-m", "evals.run", "--dataset", str(bad_file), "--min-routing-acc", "0.9"],
        cwd=str(server_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert bad_proc.returncode == 1
    assert "SUMMARY [FAIL]" in bad_proc.stdout
