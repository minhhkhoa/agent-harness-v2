#//- redis checkpointer cô lập theo (project_code, tenant_id, session_id) kèm sliding window
from typing import Protocol

from redis.asyncio import Redis

from app.core.context import ExecutionContext
from app.memory.contract import (
    MemoryCheckpointState,
    MemoryMessage,
    MemoryWindow,
    utc_now_iso,
)


class _SummarizerHook(Protocol):
    #//- hook gọi tác vụ nền tóm tắt hội thoại khi cần
    def schedule(self, ctx: ExecutionContext) -> object: ...


def _normalize_segment(value: str | None, field_name: str, fallback: str | None = None) -> str:
    #//- chuẩn hóa từng đoạn keyspace và chặn giá trị rỗng để tránh rò rỉ dữ liệu
    cleaned = (value or "").strip()
    if cleaned:
        return cleaned
    if fallback is not None:
        return fallback
    raise ValueError(f"{field_name} must not be empty")


class RedisShortTermMemory:
    #//- triển khai MemoryProvider lưu checkpoint hội thoại ngắn hạn trên redis
    def __init__(
        self,
        redis_client: Redis,
        key_prefix: str = "agent_brain",
        max_history_messages: int = 60,
        ttl_seconds: int = 604800,
        summarizer: _SummarizerHook | None = None,
    ) -> None:
        if max_history_messages < 1:
            raise ValueError("max_history_messages must be >= 1")
        if ttl_seconds < 0:
            raise ValueError("ttl_seconds must be >= 0")
        self._redis = redis_client
        self._prefix = key_prefix.strip(":")
        self._max_history_messages = max_history_messages
        self._ttl_seconds = ttl_seconds
        #//- giới hạn lưu trữ an toàn để vừa giữ tin cũ cho summarizer vừa tránh phình ram vô hạn
        self._storage_cap = max(max_history_messages * 4, 200)
        self._summarizer = summarizer

    def set_summarizer(self, summarizer: _SummarizerHook | None) -> None:
        #//- gắn background summarizer sau khi khởi tạo để tránh phụ thuộc vòng
        self._summarizer = summarizer

    def checkpoint_key(self, ctx: ExecutionContext) -> str:
        #//- định dạng key chuẩn agent_brain:{project_code}:{tenant_id}:cp:{session_id}
        project = _normalize_segment(ctx.project_code, "project_code")
        tenant = _normalize_segment(ctx.tenant_id, "tenant_id", fallback="default")
        session = _normalize_segment(ctx.session_id, "session_id")
        return f"{self._prefix}:{project}:{tenant}:cp:{session}"

    async def load_checkpoint(self, ctx: ExecutionContext) -> MemoryCheckpointState:
        #//- đọc nguyên trạng thái checkpoint từ redis; trả rỗng nếu chưa tồn tại
        raw = await self._redis.get(self.checkpoint_key(ctx))
        if not raw:
            return MemoryCheckpointState()
        return MemoryCheckpointState.model_validate_json(raw)

    async def has_history(self, ctx: ExecutionContext) -> bool:
        #//- kiểm tra session hiện tại đã có lịch sử hay bản tóm tắt hay chưa
        state = await self.load_checkpoint(ctx)
        return bool(state.messages or (state.summary and state.summary.strip()))

    async def load_window(self, ctx: ExecutionContext) -> MemoryWindow:
        #//- trả về cửa sổ tối đa max_history_messages tin nhắn gần nhất kèm summary (nếu có)
        state = await self.load_checkpoint(ctx)
        total = len(state.messages)
        window_msgs = state.messages[-self._max_history_messages :] if total > self._max_history_messages else list(state.messages)
        return MemoryWindow(
            messages=window_msgs,
            summary=state.summary,
            total_messages=total,
        )

    async def save_checkpoint(self, ctx: ExecutionContext, state: MemoryCheckpointState) -> None:
        #//- ghi trạng thái checkpoint vào redis và áp dụng ttl nếu được cấu hình
        payload = state.model_copy(update={"updated_at": utc_now_iso()})
        key = self.checkpoint_key(ctx)
        serialized = payload.model_dump_json()
        if self._ttl_seconds > 0:
            await self._redis.set(key, serialized, ex=self._ttl_seconds)
        else:
            await self._redis.set(key, serialized)

    async def append_messages(
        self,
        ctx: ExecutionContext,
        messages: list[MemoryMessage],
    ) -> MemoryCheckpointState:
        #//- nối thêm tin nhắn mới vào checkpoint hiện có và cắt trần lưu trữ an toàn
        state = await self.load_checkpoint(ctx)
        if not messages:
            return state
        combined = [*state.messages, *messages]
        if len(combined) > self._storage_cap:
            combined = combined[-self._storage_cap :]
        next_state = MemoryCheckpointState(
            messages=combined,
            summary=state.summary,
            updated_at=utc_now_iso(),
        )
        await self.save_checkpoint(ctx, next_state)
        return next_state

    async def summarize_if_needed(self, ctx: ExecutionContext) -> bool:
        #//- kích hoạt background auto summarizer nếu số tin nhắn vượt max_history_messages
        if self._summarizer is None:
            return False
        state = await self.load_checkpoint(ctx)
        if len(state.messages) <= self._max_history_messages:
            return False
        return self._summarizer.schedule(ctx) is not None
