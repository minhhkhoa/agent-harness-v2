#//- kiểm thử đơn vị cho RedisShortTermMemory: cô lập tenant, sliding window, restart, ttl và keyspace
import pytest

from app.core.context import ExecutionContext
from app.core.errors import AppError
from app.memory import (
    MemoryCheckpointState,
    MemoryMessage,
    RedisShortTermMemory,
)


class _FakePipeline:
    #//- giả lập pipeline redis hỗ trợ watch/multi/execute có phát hiện xung đột WatchError
    def __init__(self, redis: "_FakeRedis") -> None:
        self._redis = redis
        self._watched: dict[str, int] = {}
        self._commands: list[tuple[str, tuple[object, ...], dict[str, object]]] = []
        self._in_multi = False

    async def __aenter__(self) -> "_FakePipeline":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._watched.clear()
        self._commands.clear()
        self._in_multi = False

    async def watch(self, key: str) -> bool:
        self._watched[key] = self._redis.versions.get(key, 0)
        return True

    async def unwatch(self) -> bool:
        self._watched.clear()
        return True

    async def get(self, key: str) -> str | None:
        return self._redis.data.get(key)

    def multi(self) -> None:
        self._in_multi = True
        self._commands.clear()

    def set(self, key: str, value: str, ex: int | None = None) -> "_FakePipeline":
        self._commands.append(("set", (key, value), {"ex": ex}))
        return self

    async def execute(self) -> list[object]:
        from redis.exceptions import WatchError

        for key, version in self._watched.items():
            if self._redis.versions.get(key, 0) != version:
                raise WatchError("watched key changed")
        results: list[object] = []
        for cmd, args, kwargs in self._commands:
            if cmd == "set":
                key, value = str(args[0]), str(args[1])
                ex = kwargs.get("ex")
                self._redis.data[key] = value
                self._redis.ttls[key] = int(ex) if isinstance(ex, int) else None
                self._redis.versions[key] = self._redis.versions.get(key, 0) + 1
                results.append(True)
        self._watched.clear()
        self._commands.clear()
        self._in_multi = False
        return results


class _FakeRedis:
    #//- giả lập redis tối giản hỗ trợ get/set có ttl và pipeline watch/multi/exec
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}
        self.versions: dict[str, int] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.data[key] = value
        self.ttls[key] = ex
        self.versions[key] = self.versions.get(key, 0) + 1
        return True

    def pipeline(self, transaction: bool = True) -> _FakePipeline:
        assert transaction is True
        return _FakePipeline(self)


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
async def test_rejects_colon_and_whitespace_in_keyspace_segments() -> None:
    #//- chặn ký tự ':' hoặc khoảng trắng trong project_code/tenant_id/session_id bằng AppError 400
    memory = RedisShortTermMemory(_FakeRedis())  # type: ignore[arg-type]

    for bad_ctx in (
        _ctx("demo:evil", "default", "s1"),
        _ctx("demo", "loc:01", "s1"),
        _ctx("demo", "default", "s1:other"),
        _ctx("demo proj", "default", "s1"),
        _ctx("demo", "loc 01", "s1"),
    ):
        with pytest.raises(AppError) as exc:
            memory.checkpoint_key(bad_ctx)
        assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_backward_compatible_load_for_messages_without_id() -> None:
    #//- checkpoint json cũ chưa có trường id phải nhận id tất định giống nhau giữa các lần đọc
    redis = _FakeRedis()
    memory = RedisShortTermMemory(redis)  # type: ignore[arg-type]
    ctx = _ctx("demo", "default", "legacy_sess")
    redis.data[memory.checkpoint_key(ctx)] = '{"messages":[{"role":"user","content":"cũ"}],"summary":null}'

    state1 = await memory.load_checkpoint(ctx)
    state2 = await memory.load_checkpoint(ctx)
    assert len(state1.messages) == 1
    assert state1.messages[0].content == "cũ"
    assert state1.messages[0].id.startswith("legacy_")
    assert state1.messages[0].id == state2.messages[0].id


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
