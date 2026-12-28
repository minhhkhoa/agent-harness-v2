#//- redis checkpointer cô lập theo (project_code, tenant_id, session_id) kèm sliding window và cập nhật nguyên tử
import re
from collections.abc import Callable
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import WatchError

from app.core.context import ExecutionContext
from app.core.enums import DEFAULT_TENANT_ID
from app.core.errors import AppError
from app.memory.contract import (
    MemoryCheckpointState,
    MemoryMessage,
    MemoryWindow,
    utc_now_iso,
)

#//- chặn dấu ':' và ký tự khoảng trắng bên trong segment để không phá cấu trúc key redis
_INVALID_SEGMENT_RE = re.compile(r"[:\s]")
_DEFAULT_WATCH_RETRIES = 5


class _SummarizerHook(Protocol):
    #//- hook gọi tác vụ nền tóm tắt hội thoại khi cần
    def schedule(self, ctx: ExecutionContext) -> object: ...


def validate_keyspace_segment(value: str | None, field_name: str, fallback: str | None = None) -> str:
    #//- chuẩn hóa segment keyspace và từ chối giá trị rỗng, chứa ':' hoặc khoảng trắng bất thường
    cleaned = (value or "").strip()
    if not cleaned:
        if fallback is not None:
            return fallback
        raise AppError(f"{field_name} must not be empty", status_code=400, code="bad_request")
    if _INVALID_SEGMENT_RE.search(cleaned):
        raise AppError(f"{field_name} must not contain ':' or whitespace", status_code=400, code="bad_request")
    return cleaned


class RedisShortTermMemory:
    #//- triển khai MemoryProvider lưu checkpoint hội thoại ngắn hạn trên redis với watch/multi/exec
    def __init__(
        self,
        redis_client: Redis,
        key_prefix: str = "agent_brain",
        max_history_messages: int = 60,
        ttl_seconds: int = 604800,
        summarizer: _SummarizerHook | None = None,
        watch_max_retries: int = _DEFAULT_WATCH_RETRIES,
    ) -> None:
        if max_history_messages < 1:
            raise ValueError("max_history_messages must be >= 1")
        if ttl_seconds < 0:
            raise ValueError("ttl_seconds must be >= 0")
        if watch_max_retries < 1:
            raise ValueError("watch_max_retries must be >= 1")
        self._redis = redis_client
        self._prefix = key_prefix.strip(":")
        self._max_history_messages = max_history_messages
        self._ttl_seconds = ttl_seconds
        self._watch_max_retries = watch_max_retries
        #//- giới hạn lưu trữ an toàn để vừa giữ tin cũ cho summarizer vừa tránh phình ram vô hạn
        self._storage_cap = max(max_history_messages * 4, 200)
        self._summarizer = summarizer

    def set_summarizer(self, summarizer: _SummarizerHook | None) -> None:
        #//- gắn background summarizer sau khi khởi tạo để tránh phụ thuộc vòng
        self._summarizer = summarizer

    def checkpoint_key(self, ctx: ExecutionContext) -> str:
        #//- định dạng key chuẩn agent_brain:{project_code}:{tenant_id}:cp:{session_id}
        project = validate_keyspace_segment(ctx.project_code, "project_code")
        tenant = validate_keyspace_segment(ctx.tenant_id, "tenant_id", fallback=DEFAULT_TENANT_ID)
        session = validate_keyspace_segment(ctx.session_id, "session_id")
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

    async def _update_checkpoint_atomic(
        self,
        ctx: ExecutionContext,
        mutator: Callable[[MemoryCheckpointState], MemoryCheckpointState | None],
    ) -> MemoryCheckpointState:
        #//- cập nhật checkpoint bằng optimistic locking watch/multi/exec để chống ghi đè đồng thời
        key = self.checkpoint_key(ctx)
        for _ in range(self._watch_max_retries):
            async with self._redis.pipeline(transaction=True) as pipe:
                try:
                    await pipe.watch(key)
                    raw = await pipe.get(key)
                    current = MemoryCheckpointState.model_validate_json(raw) if raw else MemoryCheckpointState()
                    updated = mutator(current)
                    if updated is None:
                        await pipe.unwatch()
                        return current
                    payload = updated.model_copy(update={"updated_at": utc_now_iso()})
                    serialized = payload.model_dump_json()
                    pipe.multi()
                    if self._ttl_seconds > 0:
                        pipe.set(key, serialized, ex=self._ttl_seconds)
                    else:
                        pipe.set(key, serialized)
                    await pipe.execute()
                    return payload
                except WatchError:
                    continue
        raise RuntimeError(f"failed to update checkpoint atomically after {self._watch_max_retries} retries: {key}")

    async def append_messages(
        self,
        ctx: ExecutionContext,
        messages: list[MemoryMessage],
    ) -> MemoryCheckpointState:
        #//- nối thêm tin nhắn mới một cách nguyên tử, giữ nguyên summary mới nhất và cắt trần an toàn
        if not messages:
            return await self.load_checkpoint(ctx)

        def _mutate(state: MemoryCheckpointState) -> MemoryCheckpointState:
            combined = [*state.messages, *messages]
            if len(combined) > self._storage_cap:
                combined = combined[-self._storage_cap :]
            return MemoryCheckpointState(
                messages=combined,
                summary=state.summary,
                updated_at=utc_now_iso(),
            )

        return await self._update_checkpoint_atomic(ctx, _mutate)

    async def apply_summary(
        self,
        ctx: ExecutionContext,
        summarized_ids: set[str],
        new_summary: str,
    ) -> MemoryCheckpointState:
        #//- lọc bỏ đúng các tin nhắn đã tóm tắt theo id và lưu summary mới một cách nguyên tử
        def _mutate(state: MemoryCheckpointState) -> MemoryCheckpointState:
            remaining = [msg for msg in state.messages if msg.id not in summarized_ids]
            return MemoryCheckpointState(
                messages=remaining,
                summary=new_summary,
                updated_at=utc_now_iso(),
            )

        return await self._update_checkpoint_atomic(ctx, _mutate)

    async def summarize_if_needed(self, ctx: ExecutionContext) -> bool:
        #//- kích hoạt background auto summarizer nếu số tin nhắn vượt max_history_messages
        if self._summarizer is None:
            return False
        state = await self.load_checkpoint(ctx)
        if len(state.messages) <= self._max_history_messages:
            return False
        return self._summarizer.schedule(ctx) is not None
