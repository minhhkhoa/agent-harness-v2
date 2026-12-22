#//- kiểm thử đơn vị cho BackgroundSummarizer: >60 tin, distributed lock, không mất tin mới và ghi usage
import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.core.context import ExecutionContext
from app.llm.contract import LLMChunk, LLMResponse
from app.memory import BackgroundSummarizer, MemoryMessage, RedisShortTermMemory


class _FakeLockRedis:
    #//- giả lập redis hỗ trợ get, set(nx/ex) và eval lua giải phóng lock đúng chủ sở hữu
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.data:
            return False
        self.data[key] = value
        return True

    async def eval(self, _script: str, numkeys: int, key: str, token: str) -> int:
        if numkeys == 1 and self.data.get(key) == token:
            del self.data[key]
            return 1
        return 0


class _FakeSummaryLLM:
    #//- mock llm cho summarizer có thể tạo độ trễ để test race condition và lock
    def __init__(self, delay_seconds: float = 0.0, summary_text: str = "Bản tóm tắt ngắn gọn.") -> None:
        self.delay_seconds = delay_seconds
        self.summary_text = summary_text
        self.calls = 0

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> LLMResponse:
        self.calls += 1
        assert feature == "memory:summarizer"
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        return LLMResponse(
            content=self.summary_text,
            model="summary-model",
            tier_name="tier1",
            prompt_tokens=100,
            completion_tokens=25,
            total_tokens=125,
        )

    async def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> AsyncIterator[LLMChunk]:
        yield LLMChunk(done=True)


class _SpyUsageRecorder:
    #//- ghi nhận mọi lần summarizer báo usage token
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    async def record(
        self,
        ctx: ExecutionContext,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        feature: str = "default",
        date_str: str | None = None,
    ) -> None:
        self.records.append(
            {
                "project_code": ctx.project_code,
                "tenant_id": ctx.tenant_id,
                "model": model,
                "total_tokens": total_tokens,
                "feature": feature,
            }
        )


def _ctx(tenant: str = "loc_01", session: str = "sess_long") -> ExecutionContext:
    return ExecutionContext(project_code="demo", tenant_id=tenant, session_id=session)


@pytest.mark.asyncio
async def test_summarizer_triggers_over_60_messages_and_records_usage() -> None:
    #//- bơm 65 tin (>60) phải nén 45 tin cũ vào summary, giữ 20 tin mới và ghi usage
    redis = _FakeLockRedis()
    memory = RedisShortTermMemory(redis, max_history_messages=60)  # type: ignore[arg-type]
    llm = _FakeSummaryLLM(summary_text="Khách muốn đặt lịch sáng thứ 2.")
    usage = _SpyUsageRecorder()
    summarizer = BackgroundSummarizer(
        memory=memory,
        redis_client=redis,  # type: ignore[arg-type]
        llm_gateway=llm,
        usage_recorder=usage,
        trigger_messages=60,
        keep_recent_messages=20,
    )
    memory.set_summarizer(summarizer)

    ctx = _ctx()
    batch = [MemoryMessage(role="user", content=f"tin-{i}") for i in range(65)]
    await memory.append_messages(ctx, batch)

    scheduled = await memory.summarize_if_needed(ctx)
    assert scheduled is True
    await summarizer.aclose()

    state = await memory.load_checkpoint(ctx)
    assert state.summary == "Khách muốn đặt lịch sáng thứ 2."
    assert len(state.messages) == 20
    assert state.messages[0].content == "tin-45"
    assert state.messages[-1].content == "tin-64"
    assert llm.calls == 1
    assert usage.records == [
        {
            "project_code": "demo",
            "tenant_id": "loc_01",
            "model": "summary-model",
            "total_tokens": 125,
            "feature": "memory:summarizer",
        }
    ]
    #//- lock phải được giải phóng sạch sau khi chạy xong
    assert summarizer.lock_key(ctx) not in redis.data


@pytest.mark.asyncio
async def test_distributed_lock_prevents_concurrent_duplicate_summaries() -> None:
    #//- 2 coroutine cùng session_id chạy đồng thời chỉ được 1 lần gọi llm summarize
    redis = _FakeLockRedis()
    memory = RedisShortTermMemory(redis, max_history_messages=10)  # type: ignore[arg-type]
    llm = _FakeSummaryLLM(delay_seconds=0.05)
    summarizer = BackgroundSummarizer(
        memory=memory,
        redis_client=redis,  # type: ignore[arg-type]
        llm_gateway=llm,
        trigger_messages=10,
        keep_recent_messages=4,
    )
    ctx = _ctx(session="race_sess")
    await memory.append_messages(ctx, [MemoryMessage(role="user", content=f"m-{i}") for i in range(15)])

    r1, r2 = await asyncio.gather(
        summarizer.summarize_if_needed(ctx),
        summarizer.summarize_if_needed(ctx),
    )
    assert sorted([r1, r2]) == [False, True]
    assert llm.calls == 1


@pytest.mark.asyncio
async def test_summarizer_preserves_new_messages_appended_during_llm_call() -> None:
    #//- tin nhắn mới ghi thêm trong lúc llm đang tóm tắt không được bị ghi đè mất
    redis = _FakeLockRedis()
    memory = RedisShortTermMemory(redis, max_history_messages=10)  # type: ignore[arg-type]
    llm = _FakeSummaryLLM(delay_seconds=0.05)
    summarizer = BackgroundSummarizer(
        memory=memory,
        redis_client=redis,  # type: ignore[arg-type]
        llm_gateway=llm,
        trigger_messages=10,
        keep_recent_messages=4,
    )
    ctx = _ctx(session="append_during_sum")
    await memory.append_messages(ctx, [MemoryMessage(role="user", content=f"old-{i}") for i in range(12)])

    task = asyncio.create_task(summarizer.summarize_if_needed(ctx))
    await asyncio.sleep(0.01)
    await memory.append_messages(ctx, [MemoryMessage(role="user", content="brand-new-msg")])
    updated = await task

    assert updated is True
    state = await memory.load_checkpoint(ctx)
    assert state.summary == "Bản tóm tắt ngắn gọn."
    assert any(m.content == "brand-new-msg" for m in state.messages)
