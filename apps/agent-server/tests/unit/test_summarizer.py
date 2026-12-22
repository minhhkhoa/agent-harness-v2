#//- kiểm thử đơn vị cho BackgroundSummarizer: >60 tin, lock, timeout an toàn, chạm storage_cap và ghi usage
import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from redis.exceptions import WatchError

from app.core.context import ExecutionContext
from app.llm.contract import LLMChunk, LLMResponse
from app.memory import BackgroundSummarizer, MemoryMessage, RedisShortTermMemory


class _FakePipeline:
    #//- giả lập redis pipeline có optimistic locking watch/multi/exec
    def __init__(self, redis: "_FakeLockRedis") -> None:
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


class _FakeLockRedis:
    #//- giả lập redis hỗ trợ get, set(nx/ex), eval lua và pipeline watch/multi/exec
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.versions: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.data:
            return False
        self.data[key] = value
        self.versions[key] = self.versions.get(key, 0) + 1
        return True

    async def eval(self, _script: str, numkeys: int, key: str, token: str) -> int:
        if numkeys == 1 and self.data.get(key) == token:
            del self.data[key]
            self.versions[key] = self.versions.get(key, 0) + 1
            return 1
        return 0

    def pipeline(self, transaction: bool = True) -> _FakePipeline:
        assert transaction is True
        return _FakePipeline(self)


class _FakeSummaryLLM:
    #//- mock llm cho summarizer có thể tạo độ trễ để test race condition, lock và timeout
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
        cached_tokens: int = 0,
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
async def test_summarizer_preserves_new_messages_and_summary_when_hitting_storage_cap() -> None:
    #//- chạm trần _storage_cap khi đang tóm tắt vẫn không lệch cutoff, không mất tin mới và giữ summary
    redis = _FakeLockRedis()
    memory = RedisShortTermMemory(redis, max_history_messages=10)  # type: ignore[arg-type]
    #//- storage_cap mặc định của max_history_messages=10 là 200
    llm = _FakeSummaryLLM(delay_seconds=0.05, summary_text="Tóm tắt khi chạm cap.")
    summarizer = BackgroundSummarizer(
        memory=memory,
        redis_client=redis,  # type: ignore[arg-type]
        llm_gateway=llm,
        trigger_messages=10,
        keep_recent_messages=5,
    )
    ctx = _ctx(session="cap_sess")
    initial = [MemoryMessage(role="user", content=f"init-{i}") for i in range(200)]
    await memory.append_messages(ctx, initial)

    #//- trong lúc summarizer đang chạy, append thêm 10 tin khiến 10 tin đầu bị đẩy khỏi storage_cap
    task = asyncio.create_task(summarizer.summarize_if_needed(ctx))
    await asyncio.sleep(0.01)
    extra = [MemoryMessage(role="user", content=f"new-{i}") for i in range(10)]
    await memory.append_messages(ctx, extra)
    updated = await task

    assert updated is True
    state = await memory.load_checkpoint(ctx)
    assert state.summary == "Tóm tắt khi chạm cap."
    contents = [m.content for m in state.messages]
    #//- 5 tin cuối của init (195..199) + toàn bộ 10 tin mới (0..9) phải còn nguyên vẹn
    assert contents == [f"init-{i}" for i in range(195, 200)] + [f"new-{i}" for i in range(10)]


@pytest.mark.asyncio
async def test_summarizer_enforces_llm_timeout_shorter_than_lock_ttl() -> None:
    #//- chặn cấu hình timeout >= lock_ttl và tự hủy lệnh llm vượt timeout, giải phóng lock sạch
    redis = _FakeLockRedis()
    memory = RedisShortTermMemory(redis, max_history_messages=10)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        BackgroundSummarizer(
            memory=memory,
            redis_client=redis,  # type: ignore[arg-type]
            llm_gateway=_FakeSummaryLLM(),
            trigger_messages=10,
            keep_recent_messages=4,
            lock_ttl_seconds=10,
            llm_timeout_seconds=10.0,
        )

    slow_llm = _FakeSummaryLLM(delay_seconds=0.3)
    summarizer = BackgroundSummarizer(
        memory=memory,
        redis_client=redis,  # type: ignore[arg-type]
        llm_gateway=slow_llm,
        trigger_messages=10,
        keep_recent_messages=4,
        lock_ttl_seconds=5,
        llm_timeout_seconds=0.05,
    )
    ctx = _ctx(session="timeout_sess")
    await memory.append_messages(ctx, [MemoryMessage(role="user", content=f"t-{i}") for i in range(12)])

    updated = await summarizer.summarize_if_needed(ctx)
    assert updated is False
    assert summarizer.lock_key(ctx) not in redis.data


@pytest.mark.asyncio
async def test_summarizer_trims_legacy_checkpoint_messages_without_id() -> None:
    #//- checkpoint json cũ chưa có trường id vẫn bị lọc đúng các tin cũ sau khi tóm tắt
    import json

    redis = _FakeLockRedis()
    memory = RedisShortTermMemory(redis, max_history_messages=6)  # type: ignore[arg-type]
    llm = _FakeSummaryLLM(summary_text="Tóm tắt legacy.")
    summarizer = BackgroundSummarizer(
        memory=memory,
        redis_client=redis,  # type: ignore[arg-type]
        llm_gateway=llm,
        trigger_messages=6,
        keep_recent_messages=2,
    )
    ctx = _ctx(session="legacy_sum")
    legacy_payload = {
        "messages": [{"role": "user", "content": f"old-{i}"} for i in range(8)],
        "summary": None,
    }
    redis.data[memory.checkpoint_key(ctx)] = json.dumps(legacy_payload)

    updated = await summarizer.summarize_if_needed(ctx)
    assert updated is True
    state = await memory.load_checkpoint(ctx)
    assert state.summary == "Tóm tắt legacy."
    assert [m.content for m in state.messages] == ["old-6", "old-7"]


def test_summarizer_trims_long_assistant_and_skips_empty_messages() -> None:
    #//- xác nhận prompt tóm tắt cấm lưu dữ liệu biến động, bỏ dòng rỗng và cắt assistant dài quá 200 ký tự
    redis = _FakeLockRedis()
    memory = RedisShortTermMemory(redis, max_history_messages=10)  # type: ignore[arg-type]
    summarizer = BackgroundSummarizer(
        memory=memory,
        redis_client=redis,  # type: ignore[arg-type]
        llm_gateway=_FakeSummaryLLM(),
        trigger_messages=10,
        keep_recent_messages=4,
    )
    msgs = [
        MemoryMessage(role="user", content="Tôi tên Minh"),
        MemoryMessage(role="assistant", content="   "),
        MemoryMessage(role="assistant", content="A" * 250),
    ]
    built = summarizer._build_messages(existing_summary=None, older_messages=msgs)
    system_text = built[0]["content"]
    user_text = built[1]["content"]

    assert "under 100 words" in system_text
    assert "temporary prices" in system_text
    assert "user: Tôi tên Minh" in user_text
    assert f"assistant: {'A' * 200}..." in user_text
    assert "A" * 201 not in user_text
    assert "assistant:    " not in user_text
