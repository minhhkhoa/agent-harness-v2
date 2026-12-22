#//- kiểm thử đơn vị cho RedisShortTermMemory: cô lập tenant, sliding window, restart và ttl
import pytest

from app.core.context import ExecutionContext
from app.memory import (
    MemoryCheckpointState,
    MemoryMessage,
    RedisShortTermMemory,
)


class _FakeRedis:
    #//- giả lập redis tối giản hỗ trợ get/set có lưu ttl để kiểm thử độc lập
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.data[key] = value
        self.ttls[key] = ex
        return True


def _ctx(project: str = "demo", tenant: str = "default", session: str = "sess_1") -> ExecutionContext:
    return ExecutionContext(project_code=project, tenant_id=tenant, session_id=session)


@pytest.mark.asyncio
async def test_checkpoint_key_format_and_ttl() -> None:
    #//- khóa phải đúng format agent_brain:{project_code}:{tenant_id}:cp:{session_id} và gắn ttl
    redis = _FakeRedis()
    memory = RedisShortTermMemory(redis, max_history_messages=60, ttl_seconds=3600)  # type: ignore[arg-type]
    ctx = _ctx("shop_a", "loc_01", "s_100")

    assert memory.checkpoint_key(ctx) == "agent_brain:shop_a:loc_01:cp:s_100"
    assert await memory.has_history(ctx) is False

    await memory.append_messages(ctx, [MemoryMessage(role="user", content="Xin chào")])
    assert await memory.has_history(ctx) is True
    assert redis.ttls["agent_brain:shop_a:loc_01:cp:s_100"] == 3600


@pytest.mark.asyncio
async def test_tenant_and_project_isolation_with_same_session_id() -> None:
    #//- cùng session_id nhưng khác tenant_id hoặc project_code tuyệt đối không đọc chéo dữ liệu
    redis = _FakeRedis()
    memory = RedisShortTermMemory(redis)  # type: ignore[arg-type]

    ctx_default = _ctx("demo", "default", "shared_session")
    ctx_loc_01 = _ctx("demo", "loc_01", "shared_session")
    ctx_other_proj = _ctx("other", "loc_01", "shared_session")

    await memory.append_messages(ctx_default, [MemoryMessage(role="user", content="Tin của default")])
    await memory.append_messages(ctx_loc_01, [MemoryMessage(role="user", content="Tin của loc_01")])
    await memory.append_messages(ctx_other_proj, [MemoryMessage(role="user", content="Tin của project khác")])

    win_default = await memory.load_window(ctx_default)
    win_loc_01 = await memory.load_window(ctx_loc_01)
    win_other_proj = await memory.load_window(ctx_other_proj)

    assert [m.content for m in win_default.messages] == ["Tin của default"]
    assert [m.content for m in win_loc_01.messages] == ["Tin của loc_01"]
    assert [m.content for m in win_other_proj.messages] == ["Tin của project khác"]


@pytest.mark.asyncio
async def test_restart_persistence_keeps_conversation_state() -> None:
    #//- khởi tạo instance memory mới trên cùng redis phải đọc lại nguyên mạch chat và summary
    redis = _FakeRedis()
    ctx = _ctx("demo", "loc_01", "persist_sess")

    mem_before = RedisShortTermMemory(redis)  # type: ignore[arg-type]
    await mem_before.save_checkpoint(
        ctx,
        MemoryCheckpointState(
            messages=[
                MemoryMessage(role="user", content="Câu 1"),
                MemoryMessage(role="assistant", content="Đáp 1"),
            ],
            summary="Khách đã chào hỏi.",
        ),
    )

    mem_after = RedisShortTermMemory(redis)  # type: ignore[arg-type]
    window = await mem_after.load_window(ctx)
    assert window.summary == "Khách đã chào hỏi."
    assert [(m.role, m.content) for m in window.messages] == [
        ("user", "Câu 1"),
        ("assistant", "Đáp 1"),
    ]


@pytest.mark.asyncio
async def test_sliding_window_caps_returned_messages_but_keeps_storage() -> None:
    #//- load_window chỉ trả tối đa max_history_messages tin mới nhất, còn storage giữ đủ để summarizer xử lý sau
    redis = _FakeRedis()
    ctx = _ctx("demo", "default", "long_sess")
    memory = RedisShortTermMemory(redis, max_history_messages=4)  # type: ignore[arg-type]

    batch = [MemoryMessage(role="user", content=f"msg-{i}") for i in range(10)]
    await memory.append_messages(ctx, batch)

    window = await memory.load_window(ctx)
    assert window.total_messages == 10
    assert [m.content for m in window.messages] == ["msg-6", "msg-7", "msg-8", "msg-9"]
    assert await memory.summarize_if_needed(ctx) is False
