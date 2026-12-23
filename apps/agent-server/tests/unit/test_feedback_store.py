#//- kiểm thử đơn vị cho trace snapshot, feedback store, csat, golden dataset export và hook pipeline (đợt 6a)
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.core.context import ExecutionContext
from app.core.errors import AppError
from app.core.schemas import AgentMetadata, EcosystemResponse
from app.feedback import (
    FeedbackCreateRequest,
    RedisFeedbackStore,
    RedisTraceSnapshotStore,
    TraceSnapshot,
    build_trace_snapshot,
    save_trace_snapshot,
)
from app.llm.contract import LLMChunk, LLMResponse
from app.observability.trace import TraceRecord, TraceStep
from app.runtime.pipeline import ExecutionPipeline
from app.runtime.schemas import ChatRequest


class _FakePipeline:
    #//- giả lập redis pipeline để commit atomic set + zadd trong unit test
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
    #//- redis giả lập gọn hỗ trợ get/set (kèm ttl), zadd/zrevrange/zrem và pipeline
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}
        self.zsets: dict[str, dict[str, float]] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.kv[key] = value
        self.ttls[key] = ex
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        bucket = self.zsets.setdefault(key, {})
        added = 0
        for member, score in mapping.items():
            if member not in bucket:
                added += 1
            bucket[member] = float(score)
        return added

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
    #//- registry giả lập trả về 1 agent công khai để test pipeline hook
    async def get_ecosystem(self, project_code: str, tenant_id: str) -> EcosystemResponse:
        return EcosystemResponse(
            project_code=project_code,
            tenant_id=tenant_id,
            agents=[
                AgentMetadata(
                    id="agent_demo",
                    name="Demo Agent",
                    description="agent thử nghiệm",
                    system_prompt="bạn là trợ lý thử nghiệm",
                    access_level="PUBLIC",
                    tool_ids=[],
                )
            ],
            tools=[],
            rag_datasets=[],
        )


class _FakeGateway:
    #//- llm gateway giả lập cho sync và stream
    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        _ = (messages, tools, context, feature)
        return LLMResponse(
            content="Câu trả lời đầy đủ " + ("x" * 600),
            model="demo-model",
            tier_name="tier1",
            prompt_tokens=10,
            completion_tokens=20,
            total_tokens=30,
        )

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]:
        _ = (messages, tools, context, feature)
        yield LLMChunk(delta="Xin chào ", model="demo-model", tier_name="tier1")
        yield LLMChunk(delta="anh!", model="demo-model", tier_name="tier1", total_tokens=15)


class _BrokenSnapshotStore:
    #//- store cố tình ném lỗi để kiểm tra pipeline không bị sập vì lỗi redis phụ
    async def save_trace_snapshot(self, snapshot: TraceSnapshot) -> None:
        _ = snapshot
        raise RuntimeError("redis unavailable")

    async def get_trace_snapshot(
        self,
        project_code: str,
        tenant_id: str,
        trace_id: str,
    ) -> TraceSnapshot | None:
        _ = (project_code, tenant_id, trace_id)
        return None


def test_build_trace_snapshot_extracts_routing_and_tool_hops() -> None:
    record = TraceRecord(
        trace_id="tr_01",
        session_id="s_01",
        project_code="proj_a",
        tenant_id="loc_01",
        agent_id="agent_1",
        user_message="Tra cứu chính sách đổi trả",
        reply_preview="preview...",
        model="demo-model",
        latency_ms=120.5,
        steps=[
            TraceStep(name="resolve_agent", status="completed"),
            TraceStep(
                name="intent_routing",
                status="completed",
                metadata={
                    "intent": "KNOWLEDGE",
                    "selected_tools": ["search_rag", "get_policy"],
                    "router_latency_ms": 2.4,
                },
            ),
            TraceStep(name="build_prompt", status="completed"),
            TraceStep(name="search_rag", status="completed"),
            TraceStep(name="llm_invoke", status="completed"),
        ],
    )
    snap = build_trace_snapshot(record, full_reply="Chính sách đổi trả là 7 ngày.")
    assert snap.intent == "KNOWLEDGE"
    assert snap.selected_tools == ["search_rag", "get_policy"]
    assert snap.called_tools == ["search_rag"]
    assert snap.hop_count == 1
    assert snap.router_latency_ms == 2.4
    assert snap.reply == "Chính sách đổi trả là 7 ngày."


@pytest.mark.asyncio
async def test_snapshot_store_isolation_and_ttl() -> None:
    redis = _FakeRedis()
    store = RedisTraceSnapshotStore(redis, ttl_seconds=3600)  # type: ignore[arg-type]

    snap = TraceSnapshot(
        trace_id="tr_100",
        session_id="s_100",
        project_code="proj_a",
        tenant_id="loc_01",
        user_message="Xin giá dịch vụ",
        reply="Giá 100k",
        intent="KNOWLEDGE",
    )
    await store.save_trace_snapshot(snap)
    key = "agent_brain:proj_a:loc_01:trace_snapshot:tr_100"
    assert redis.ttls[key] == 3600

    #//- đúng project và đúng tenant mới đọc được
    loaded = await store.get_trace_snapshot("proj_a", "loc_01", "tr_100")
    assert loaded is not None
    assert loaded.reply == "Giá 100k"

    #//- cô lập tuyệt đối giữa tenant và giữa project
    assert await store.get_trace_snapshot("proj_a", "default", "tr_100") is None
    assert await store.get_trace_snapshot("proj_a", "loc_02", "tr_100") is None
    assert await store.get_trace_snapshot("proj_b", "loc_01", "tr_100") is None

    #//- hàm độc lập save_trace_snapshot cũng hoạt động đúng với ttl=0
    no_ttl_snap = snap.model_copy(update={"trace_id": "tr_101"})
    await save_trace_snapshot(redis, no_ttl_snap, ttl_seconds=0)  # type: ignore[arg-type]
    assert redis.ttls["agent_brain:proj_a:loc_01:trace_snapshot:tr_101"] is None

    with pytest.raises(AppError):
        await store.get_trace_snapshot("proj:a", "loc_01", "tr_100")


@pytest.mark.asyncio
async def test_feedback_store_enrich_filter_csat_and_export() -> None:
    redis = _FakeRedis()
    snapshot_store = RedisTraceSnapshotStore(redis)  # type: ignore[arg-type]
    feedback_store = RedisFeedbackStore(redis, snapshot_store=snapshot_store)  # type: ignore[arg-type]

    await snapshot_store.save_trace_snapshot(
        TraceSnapshot(
            trace_id="tr_ok",
            session_id="s1",
            project_code="demo",
            tenant_id="default",
            agent_id="sup_1",
            user_id="u1",
            user_message="1 + 1 bằng mấy?",
            reply="Bằng 2",
            intent="MATH",
            selected_tools=["calculate_math"],
            called_tools=["calculate_math"],
            hop_count=1,
            model="m1",
            latency_ms=42.0,
        )
    )
    await snapshot_store.save_trace_snapshot(
        TraceSnapshot(
            trace_id="tr_bad",
            session_id="s2",
            project_code="demo",
            tenant_id="default",
            agent_id="sup_1",
            user_message="Giờ mở cửa?",
            reply="24/7",
            intent="KNOWLEDGE",
            selected_tools=["search_rag"],
            called_tools=[],
            model="m1",
            latency_ms=80.0,
        )
    )
    #//- snapshot thuộc tenant khác không được rò sang default
    await snapshot_store.save_trace_snapshot(
        TraceSnapshot(
            trace_id="tr_other_tenant",
            session_id="s3",
            project_code="demo",
            tenant_id="loc_01",
            user_message="Câu hỏi mật",
            reply="Trả lời riêng loc_01",
        )
    )

    fb_up = await feedback_store.create_feedback(
        FeedbackCreateRequest(project_code="demo", tenant_id="default", trace_id="tr_ok", rating="up")
    )
    assert fb_up.snapshot_found is True
    assert fb_up.query == "1 + 1 bằng mấy?"
    assert fb_up.intent == "MATH"
    assert fb_up.called_tools == ["calculate_math"]

    fb_down_corrected = await feedback_store.create_feedback(
        FeedbackCreateRequest(
            project_code="demo",
            tenant_id="default",
            trace_id="tr_bad",
            rating="down",
            reason="Sai giờ mở cửa",
            corrected_answer="Mở cửa từ 8h đến 21h.",
            tags=["hours"],
        )
    )
    assert fb_down_corrected.snapshot_found is True

    fb_down_no_correction = await feedback_store.create_feedback(
        FeedbackCreateRequest(
            project_code="demo",
            tenant_id="default",
            trace_id="tr_bad",
            rating="down",
            reason="Chưa rõ",
        )
    )
    assert fb_down_no_correction.snapshot_found is True

    fb_cross = await feedback_store.create_feedback(
        FeedbackCreateRequest(
            project_code="demo",
            tenant_id="default",
            trace_id="tr_other_tenant",
            rating="down",
        )
    )
    assert fb_cross.snapshot_found is False
    assert fb_cross.query == ""

    #//- kiểm tra tổng hợp csat và phân trang
    all_page = await feedback_store.list_feedback("demo", "default", limit=2, offset=0)
    assert all_page.total == 4
    assert len(all_page.items) == 2
    assert all_page.csat.up_count == 1
    assert all_page.csat.down_count == 3
    assert all_page.csat.with_correction_count == 1
    assert all_page.csat.csat_score == 0.25

    only_corr = await feedback_store.list_feedback("demo", "default", has_correction=True)
    assert only_corr.total == 1
    assert only_corr.items[0].feedback_id == fb_down_corrected.feedback_id

    #//- kiểm tra export golden dataset
    exported = await feedback_store.export_golden_dataset("demo", "default")
    #//- fb_cross không có query nên bị loại khỏi golden dataset
    assert len(exported) == 3
    by_fb = {item.source_feedback_id: item for item in exported}
    assert by_fb[fb_up.feedback_id].expected_answer == "Bằng 2"
    assert by_fb[fb_down_corrected.feedback_id].expected_answer == "Mở cửa từ 8h đến 21h."
    assert by_fb[fb_down_corrected.feedback_id].expected_tools == ["search_rag"]
    #//- rating down không có corrected_answer thì không lấy câu gốc sai làm expected_answer
    assert by_fb[fb_down_no_correction.feedback_id].expected_answer is None

    #//- tenant loc_01 không thấy feedback của default
    loc_list = await feedback_store.list_feedback("demo", "loc_01")
    assert loc_list.total == 0


@pytest.mark.asyncio
async def test_pipeline_saves_snapshot_on_sync_and_stream() -> None:
    redis = _FakeRedis()
    snapshot_store = RedisTraceSnapshotStore(redis)  # type: ignore[arg-type]
    pipeline = ExecutionPipeline(
        registry=_FakeRegistry(),  # type: ignore[arg-type]
        llm_gateway=_FakeGateway(),
        trace_snapshot_store=snapshot_store,
    )

    sync_res = await pipeline.run_sync(
        ChatRequest(project_code="proj_x", tenant_id="loc_a", session_id="s1", message="2 + 3")
    )
    sync_snap = await snapshot_store.get_trace_snapshot("proj_x", "loc_a", sync_res.trace_id)
    assert sync_snap is not None
    #//- snapshot giữ câu trả lời đầy đủ thay vì bị cắt ở 500 ký tự
    assert len(sync_snap.reply) > 600
    assert sync_snap.intent == "MATH"

    done_trace_id = ""
    async for ev in pipeline.run_stream(
        ChatRequest(project_code="proj_x", tenant_id="loc_a", session_id="s2", message="Xin chào")
    ):
        if ev.event == "done":
            done_trace_id = str(ev.data["trace_id"])
    stream_snap = await snapshot_store.get_trace_snapshot("proj_x", "loc_a", done_trace_id)
    assert stream_snap is not None
    assert stream_snap.reply == "Xin chào anh!"
    assert stream_snap.mode == "stream"


@pytest.mark.asyncio
async def test_pipeline_survives_snapshot_store_error() -> None:
    pipeline = ExecutionPipeline(
        registry=_FakeRegistry(),  # type: ignore[arg-type]
        llm_gateway=_FakeGateway(),
        trace_snapshot_store=_BrokenSnapshotStore(),
    )
    res = await pipeline.run_sync(
        ChatRequest(project_code="proj_x", tenant_id="default", session_id="s3", message="Xin chào")
    )
    assert res.reply.startswith("Câu trả lời đầy đủ")
