#//- background auto summarizer chạy nền có distributed redis lock chống race condition
import asyncio
import logging
from typing import Protocol
from uuid import uuid4

from redis.asyncio import Redis

from app.analytics.usage_store import UsageRecorder
from app.core.context import ExecutionContext
from app.core.enums import DEFAULT_TENANT_ID
from app.llm.contract import LLMGateway
from app.memory.contract import MemoryCheckpointState, MemoryMessage
from app.memory.short_term import validate_keyspace_segment

logger = logging.getLogger(__name__)

#//- lua script xóa lock chỉ khi đúng chủ sở hữu để tránh xóa nhầm lock của worker khác
_RELEASE_LOCK_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then "
    "return redis.call('del', KEYS[1]) "
    "else return 0 end"
)

_SUMMARIZER_SYSTEM_PROMPT = (
    "You are a conversation memory summarizer. "
    "Produce a concise bullet-point summary (under 100 words) preserving key user info/preferences, "
    "confirmed decisions, important entities, and unresolved tasks. "
    "NEVER store transient or volatile values such as temporary prices, discounts, promo codes, "
    "or live metrics that must be fetched fresh. "
    "Keep the summary in the same primary language as the conversation without filler greetings."
)
_MAX_ASSISTANT_SUMMARY_CHARS = 800


class CheckpointStore(Protocol):
    #//- giao diện tối thiểu của checkpointer để summarizer đọc/ghi nguyên tử không phụ thuộc vòng
    async def load_checkpoint(self, ctx: ExecutionContext) -> MemoryCheckpointState: ...

    async def apply_summary(
        self,
        ctx: ExecutionContext,
        summarized_ids: set[str],
        new_summary: str,
    ) -> MemoryCheckpointState: ...


class BackgroundSummarizer:
    #//- tóm tắt phần hội thoại cũ ở background khi vượt ngưỡng, không block luồng stream
    def __init__(
        self,
        memory: CheckpointStore,
        redis_client: Redis,
        llm_gateway: LLMGateway | None,
        usage_recorder: UsageRecorder | None = None,
        key_prefix: str = "agent_brain",
        trigger_messages: int = 60,
        keep_recent_messages: int = 20,
        lock_ttl_seconds: int = 90,
        llm_timeout_seconds: float | None = None,
    ) -> None:
        if trigger_messages < 2:
            raise ValueError("trigger_messages must be >= 2")
        if keep_recent_messages < 1 or keep_recent_messages >= trigger_messages:
            raise ValueError("keep_recent_messages must be >= 1 and < trigger_messages")
        if lock_ttl_seconds < 5:
            raise ValueError("lock_ttl_seconds must be >= 5")

        #//- đảm bảo timeout gọi llm luôn nhỏ hơn lock_ttl_seconds kèm khoảng đệm an toàn
        resolved_timeout = (
            float(llm_timeout_seconds)
            if llm_timeout_seconds is not None
            else (lock_ttl_seconds - 10.0 if lock_ttl_seconds > 15 else lock_ttl_seconds * 0.7)
        )
        if resolved_timeout <= 0 or resolved_timeout >= lock_ttl_seconds:
            raise ValueError("llm_timeout_seconds must be > 0 and < lock_ttl_seconds")

        self._memory = memory
        self._redis = redis_client
        self._llm_gateway = llm_gateway
        self._usage_recorder = usage_recorder
        self._prefix = key_prefix.strip(":")
        self._trigger_messages = trigger_messages
        self._keep_recent_messages = keep_recent_messages
        self._lock_ttl_seconds = lock_ttl_seconds
        self._llm_timeout_seconds = resolved_timeout
        self._tasks: set[asyncio.Task[bool]] = set()

    def lock_key(self, ctx: ExecutionContext) -> str:
        #//- khóa distributed lock cô lập theo đúng (project_code, tenant_id, session_id)
        project = validate_keyspace_segment(ctx.project_code, "project_code")
        tenant = validate_keyspace_segment(ctx.tenant_id, "tenant_id", fallback=DEFAULT_TENANT_ID)
        session = validate_keyspace_segment(ctx.session_id, "session_id")
        return f"{self._prefix}:{project}:{tenant}:cp_lock:{session}"

    def _build_messages(self, existing_summary: str | None, older_messages: list[MemoryMessage]) -> list[dict[str, str]]:
        #//- ghép summary cũ (nếu có) và đoạn hội thoại cần nén; bỏ dòng rỗng và cắt assistant dài để tiết kiệm token
        transcript_lines: list[str] = []
        for m in older_messages:
            text = (m.content or "").strip()
            if not text:
                continue
            if m.role == "assistant" and len(text) > _MAX_ASSISTANT_SUMMARY_CHARS:
                text = f"{text[:_MAX_ASSISTANT_SUMMARY_CHARS]}..."
            transcript_lines.append(f"{m.role}: {text}")
        parts: list[str] = []
        if existing_summary and existing_summary.strip():
            parts.append(f"Existing summary:\n{existing_summary.strip()}")
        parts.append("Older messages to fold into the summary:\n" + "\n".join(transcript_lines))
        return [
            {"role": "system", "content": _SUMMARIZER_SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(parts)},
        ]

    async def _release_lock(self, key: str, token: str) -> None:
        #//- giải phóng distributed lock an toàn theo đúng owner token
        try:
            await self._redis.eval(_RELEASE_LOCK_LUA, 1, key, token)  # type: ignore[misc]
        except Exception:
            logger.exception("failed to release summarizer lock: %s", key)

    async def summarize_if_needed(self, ctx: ExecutionContext) -> bool:
        #//- chạy tóm tắt nếu vượt ngưỡng và chiếm được lock; lọc tin theo id để không lệch khi chạm storage cap
        if self._llm_gateway is None:
            return False

        key = self.lock_key(ctx)
        token = uuid4().hex
        acquired = await self._redis.set(key, token, nx=True, ex=self._lock_ttl_seconds)
        if not acquired:
            return False

        try:
            state = await self._memory.load_checkpoint(ctx)
            if len(state.messages) <= self._trigger_messages:
                return False

            cutoff = len(state.messages) - self._keep_recent_messages
            if cutoff <= 0:
                return False

            older = state.messages[:cutoff]
            summarized_ids = {msg.id for msg in older}
            prompt_messages = self._build_messages(state.summary, older)
            logger.info(
                "[summarizer_start] project=%s tenant=%s session=%s total=%d older=%d keep_recent=%d",
                ctx.project_code,
                ctx.tenant_id,
                ctx.session_id,
                len(state.messages),
                len(older),
                self._keep_recent_messages,
            )
            try:
                llm_res = await asyncio.wait_for(
                    self._llm_gateway.invoke(
                        prompt_messages,
                        tools=None,
                        context=ctx,
                        feature="memory:summarizer",
                    ),
                    timeout=self._llm_timeout_seconds,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "summarizer llm call timed out after %.1fs for project=%s tenant=%s session=%s",
                    self._llm_timeout_seconds,
                    ctx.project_code,
                    ctx.tenant_id,
                    ctx.session_id,
                )
                return False

            new_summary = llm_res.content.strip()
            if not new_summary:
                return False

            if self._usage_recorder is not None:
                try:
                    await self._usage_recorder.record(
                        ctx=ctx,
                        model=llm_res.model,
                        prompt_tokens=llm_res.prompt_tokens,
                        completion_tokens=llm_res.completion_tokens,
                        total_tokens=llm_res.total_tokens,
                        cached_tokens=llm_res.cached_tokens,
                        feature="memory:summarizer",
                    )
                except Exception:
                    logger.exception(
                        "failed to record summarizer usage for project=%s tenant=%s session=%s",
                        ctx.project_code,
                        ctx.tenant_id,
                        ctx.session_id,
                    )

            #//- cập nhật nguyên tử theo tập summarized_ids để giữ mọi tin nhắn chưa tóm tắt
            await self._memory.apply_summary(ctx, summarized_ids, new_summary)
            logger.info(
                "[summarizer_done] project=%s tenant=%s session=%s summarized=%d summary_chars=%d "
                "model=%s prompt=%d cached=%d completion=%d",
                ctx.project_code,
                ctx.tenant_id,
                ctx.session_id,
                len(older),
                len(new_summary),
                llm_res.model or "-",
                llm_res.prompt_tokens,
                llm_res.cached_tokens,
                llm_res.completion_tokens,
            )
            return True
        finally:
            await self._release_lock(key, token)

    def schedule(self, ctx: ExecutionContext) -> asyncio.Task[bool] | None:
        #//- đẩy tác vụ tóm tắt sang background loop để không block phản hồi sync/sse stream
        if self._llm_gateway is None:
            return None

        async def _runner() -> bool:
            try:
                return await self.summarize_if_needed(ctx)
            except Exception:
                logger.exception(
                    "background summarizer failed for project=%s tenant=%s session=%s",
                    ctx.project_code,
                    ctx.tenant_id,
                    ctx.session_id,
                )
                return False

        task = asyncio.create_task(_runner())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def aclose(self) -> None:
        #//- chờ hoặc hủy sạch các task tóm tắt nền khi server shutdown
        if not self._tasks:
            return
        pending = list(self._tasks)
        self._tasks.clear()
        await asyncio.gather(*pending, return_exceptions=True)
