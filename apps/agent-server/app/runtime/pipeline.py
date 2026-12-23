#//- lõi thực thi duy nhất dùng chung cho sync chat, sse stream và openai-compatible api
import logging
import time
from collections.abc import AsyncIterator
from typing import Any, Literal

from app.analytics.usage_store import UsageRecorder
from app.authz.rbac import authorize_agent, filter_allowed_agents
from app.core.context import ExecutionContext
from app.core.errors import ConfigError, ForbiddenError, NotFoundError
from app.core.registry import RedisRegistry
from app.core.schemas import AgentMetadata, EcosystemResponse, ToolMetadata
from app.feedback.schemas import TraceSnapshotStore, build_trace_snapshot
from app.llm.contract import LLMGateway
from app.memory.contract import MemoryMessage, MemoryProvider
from app.observability.thinking_redactor import (
    RedactedThinkingBuffer,
    clean_voice_stream_seg,
    strip_thinking_tags,
)
from app.observability.trace import (
    InMemoryTraceStore,
    TraceRecord,
    TraceStep,
    format_step_info,
)
from app.prompts.builder import PromptBuilder
from app.routing.tool_filter import DynamicToolFilter
from app.runtime.schemas import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    StreamEvent,
    UsageSummaryDTO,
)
from app.tools.builtin.executor import get_builtin_tool_contracts
from app.tools.contract import ToolContract

#//- dấu câu kết thúc cụm để gom text trước khi làm sạch voice tts (tránh mất khoảng trắng từng token)
_VOICE_BOUNDARY_CHARS = (".", "!", "?", ";", ":", "\n")
logger = logging.getLogger(__name__)


class _VoiceSentenceBuffer:
    #//- gom delta theo cụm/câu ngắn trước khi gọi clean_voice_stream_seg cho kênh voice
    def __init__(self) -> None:
        self._buf = ""

    def feed(self, text: str) -> str:
        #//- nhận đoạn text đã lọc thinking và chỉ xuất ra khi chạm dấu câu kết thúc cụm
        if not text:
            return ""
        self._buf += text
        last_idx = -1
        for ch in _VOICE_BOUNDARY_CHARS:
            idx = self._buf.rfind(ch)
            if idx > last_idx:
                last_idx = idx
        if last_idx == -1:
            return ""
        ready = self._buf[: last_idx + 1]
        self._buf = self._buf[last_idx + 1 :]
        cleaned = clean_voice_stream_seg(ready)
        return f"{cleaned} " if cleaned else ""

    def flush(self) -> str:
        #//- xả phần câu còn lại khi kết thúc stream
        if not self._buf:
            return ""
        cleaned = clean_voice_stream_seg(self._buf)
        self._buf = ""
        return cleaned


class ExecutionPipeline:
    #//- điều phối toàn bộ luồng thực thi từ context -> rbac -> prompt -> llm -> redact -> trace
    def __init__(
        self,
        registry: RedisRegistry,
        llm_gateway: LLMGateway | None,
        prompt_builder: PromptBuilder | None = None,
        trace_store: InMemoryTraceStore | None = None,
        memory_provider: MemoryProvider | None = None,
        usage_recorder: UsageRecorder | None = None,
        tool_filter: DynamicToolFilter | None = None,
        trace_snapshot_store: TraceSnapshotStore | None = None,
    ) -> None:
        self._registry = registry
        self._llm_gateway = llm_gateway
        self._prompt_builder = prompt_builder or PromptBuilder()
        self._trace_store = trace_store or InMemoryTraceStore()
        self._memory = memory_provider
        self._usage_recorder = usage_recorder
        self._tool_filter = tool_filter or DynamicToolFilter()
        self._trace_snapshot_store = trace_snapshot_store

    def build_context(self, req: ChatRequest) -> ExecutionContext:
        #//- dựng ExecutionContext bất biến từ request đầu vào
        return ExecutionContext(
            project_code=req.project_code,
            tenant_id=req.tenant_id,
            user_id=req.user_id,
            staff_id=req.staff_id,
            role_code=req.role_code,
            is_staff=req.is_staff,
            allowed_agent_ids=req.allowed_agent_ids,
            session_id=req.session_id,
            channel=req.channel,
            timezone=req.timezone,
        )

    def _require_llm_gateway(self) -> LLMGateway:
        #//- fail-fast nếu server chưa cấu hình bất kỳ tier llm nào
        if self._llm_gateway is None:
            raise ConfigError("llm gateway is not configured; check LLM_TIER*_API_KEY/MODEL")
        return self._llm_gateway

    async def list_accessible_agents(self, ctx: ExecutionContext) -> list[AgentMetadata]:
        #//- lấy danh sách agent nhìn thấy được và lọc qua rbac 3 tầng
        ecosystem = await self._registry.get_ecosystem(
            project_code=ctx.project_code,
            tenant_id=ctx.tenant_id,
        )
        return filter_allowed_agents(ctx, ecosystem.agents, ecosystem.role_policy)

    async def _resolve_agent_and_ecosystem(
        self,
        ctx: ExecutionContext,
        requested_agent_id: str | None,
    ) -> tuple[AgentMetadata, EcosystemResponse, dict[str, ToolMetadata]]:
        #//- chọn đúng agent trong phạm vi (project_code, tenant_id) và chặn nếu vi phạm rbac
        ecosystem = await self._registry.get_ecosystem(
            project_code=ctx.project_code,
            tenant_id=ctx.tenant_id,
        )
        tools_by_id = {tool.id: tool for tool in ecosystem.tools}

        if requested_agent_id and requested_agent_id.strip():
            target_id = requested_agent_id.strip()
            agent = next((a for a in ecosystem.agents if a.id == target_id), None)
            if agent is None:
                raise NotFoundError(f"agent '{target_id}' not found in project '{ctx.project_code}'")
            if not authorize_agent(ctx, agent, ecosystem.role_policy):
                raise ForbiddenError(f"access denied for agent '{target_id}'")
            return agent, ecosystem, tools_by_id

        allowed = filter_allowed_agents(ctx, ecosystem.agents, ecosystem.role_policy)
        if not allowed:
            if ecosystem.agents:
                raise ForbiddenError("no accessible agents for current role")
            raise NotFoundError(f"no agents configured for project '{ctx.project_code}'")
        return allowed[0], ecosystem, tools_by_id

    def _build_llm_messages(
        self,
        system_prompt: str,
        history: list[ChatMessage],
        user_message: str,
        summary: str | None = None,
        runtime_time_message: str | None = None,
    ) -> list[dict[str, Any]]:
        #//- giữ prefix tĩnh (system -> summary -> history) ở đầu và đẩy thời gian thực xuống cuối để tối ưu kv cache
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        if summary and summary.strip():
            messages.append(
                {
                    "role": "system",
                    "content": f"<conversation_summary>\n{summary.strip()}\n</conversation_summary>",
                }
            )
        for item in history:
            if item.role == "system":
                continue
            messages.append({"role": item.role, "content": item.content})
        if runtime_time_message and runtime_time_message.strip():
            messages.append({"role": "system", "content": runtime_time_message.strip()})
        messages.append({"role": "user", "content": user_message})
        return messages

    def _log_llm_request(
        self,
        ctx: ExecutionContext,
        mode: str,
        messages: list[dict[str, Any]],
    ) -> None:
        #//- ghi log cấu trúc mảng messages gửi sang llm (rút gọn nội dung để dễ quan sát trên console sse)
        total_chars = sum(len(str(m.get("content") or "")) for m in messages)
        lines: list[str] = []
        for idx, msg in enumerate(messages):
            role = str(msg.get("role") or "unknown")
            raw = str(msg.get("content") or "").replace("\r", "").replace("\n", " \\n ")
            preview = raw if len(raw) <= 220 else f"{raw[:220]}...(+{len(raw) - 220})"
            lines.append(f"  [{idx}] {role} ({len(str(msg.get('content') or ''))}ch): {preview}")
        logger.info(
            "[llm_request] trace=%s mode=%s msgs=%d total_chars=%d\n%s",
            ctx.trace_id,
            mode,
            len(messages),
            total_chars,
            "\n".join(lines),
        )

    def _log_llm_usage(
        self,
        ctx: ExecutionContext,
        mode: str,
        model: str,
        tier_name: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cached_tokens: int,
        latency_ms: float,
    ) -> None:
        #//- ghi log token và tỉ lệ cache hit để theo dõi hiệu quả prefix cache từng lượt
        hit_pct = round((cached_tokens / prompt_tokens) * 100, 1) if prompt_tokens > 0 else 0.0
        logger.info(
            "[llm_usage] trace=%s mode=%s project=%s tenant=%s session=%s model=%s tier=%s "
            "prompt=%d cached=%d (%.1f%%) completion=%d total=%d latency=%.1fms",
            ctx.trace_id,
            mode,
            ctx.project_code,
            ctx.tenant_id,
            ctx.session_id,
            model or "-",
            tier_name or "-",
            prompt_tokens,
            cached_tokens,
            hit_pct,
            completion_tokens,
            total_tokens,
            latency_ms,
        )

    async def _load_history_and_summary(
        self,
        ctx: ExecutionContext,
        request_history: list[ChatMessage],
    ) -> tuple[list[ChatMessage], str | None]:
        #//- nạp cửa sổ bộ nhớ ngắn hạn từ redis (nếu có) rồi nối phần lịch sử mới từ request
        incoming = [m for m in request_history if m.role != "system"]
        if self._memory is None:
            logger.info(
                "[memory_load] trace=%s project=%s tenant=%s session=%s source=none incoming=%d",
                ctx.trace_id,
                ctx.project_code,
                ctx.tenant_id,
                ctx.session_id,
                len(incoming),
            )
            return list(incoming), None
        window = await self._memory.load_window(ctx)
        stored = [
            ChatMessage(role=m.role, content=m.content, name=m.name)
            for m in window.messages
            if m.role != "system"
        ]
        summary_len = len(window.summary.strip()) if window.summary and window.summary.strip() else 0
        logger.info(
            "[memory_load] trace=%s project=%s tenant=%s session=%s source=redis "
            "stored=%d/%d incoming=%d summary_chars=%d",
            ctx.trace_id,
            ctx.project_code,
            ctx.tenant_id,
            ctx.session_id,
            len(stored),
            window.total_messages,
            len(incoming),
            summary_len,
        )
        return [*stored, *incoming], window.summary

    async def _persist_turn(
        self,
        ctx: ExecutionContext,
        req: ChatRequest,
        reply: str,
    ) -> None:
        #//- lưu lượt hội thoại vừa hoàn tất vào checkpointer và gọi hook summarizer
        if self._memory is None:
            return
        to_save: list[MemoryMessage] = [
            MemoryMessage(role=m.role, content=m.content, name=m.name)
            for m in req.history
            if m.role != "system"
        ]
        to_save.append(MemoryMessage(role="user", content=req.message))
        to_save.append(MemoryMessage(role="assistant", content=reply))
        await self._memory.append_messages(ctx, to_save)
        triggered = await self._memory.summarize_if_needed(ctx)
        logger.info(
            "[memory_save] trace=%s project=%s tenant=%s session=%s saved=%d summarizer_triggered=%s",
            ctx.trace_id,
            ctx.project_code,
            ctx.tenant_id,
            ctx.session_id,
            len(to_save),
            bool(triggered),
        )

    def _route_and_filter_tools(
        self,
        ctx: ExecutionContext,
        agent: AgentMetadata,
        ecosystem: EcosystemResponse,
        tools_by_id: dict[str, ToolMetadata],
        query: str,
    ) -> TraceStep:
        #//- lọc rbac tầng tool và phân loại intent động trên chính tập tool gắn cho agent
        t0 = time.perf_counter()
        #//- nạp mặc định 6 built-in tools trước, sau đó phủ tool của agent trên redis (trùng tên thì redis thắng)
        merged_by_name: dict[str, ToolContract] = {
            contract.name: contract for contract in get_builtin_tool_contracts()
        }
        for tid in agent.tool_ids:
            if tid in tools_by_id:
                contract = ToolContract.from_metadata(tools_by_id[tid], project_code=ctx.project_code)
                merged_by_name[contract.name] = contract
        agent_contracts = list(merged_by_name.values())
        decision, filter_result = self._tool_filter.filter(
            query,
            ctx=ctx,
            tools=agent_contracts,
            role_policy=ecosystem.role_policy,
        )
        #//- xuất top điểm bm25 để hiển thị minh bạch trên trace và console sse
        tool_scores_payload = [
            {
                "tool_name": item.tool_name,
                "score": round(item.score, 4),
                "matched_terms": item.matched_terms,
            }
            for item in decision.tool_scores
        ]
        #//- ghi log cấu trúc định tuyến intent và lọc tool để dễ theo dõi trên console sse
        logger.info(
            "[intent_routing] trace=%s project=%s tenant=%s agent=%s role=%s(%s) "
            "intent=%s conf=%.2f layer=%s router_reason=%s filter_reason=%s latency=%.3fms "
            "selected=%s denied=%s clauses=%s entities=%s",
            ctx.trace_id,
            ctx.project_code,
            ctx.tenant_id,
            agent.id,
            ctx.role_code or "-",
            decision.routing_role,
            decision.intent,
            decision.confidence,
            decision.matched_layer,
            decision.reason,
            filter_result.reason,
            decision.latency_ms,
            filter_result.selected_tools,
            filter_result.denied_tools,
            decision.active_clauses,
            decision.detected_entities,
        )
        return self._make_step(
            "intent_routing",
            tools_by_id,
            "completed",
            (time.perf_counter() - t0) * 1000,
            {
                "intent": decision.intent,
                "confidence": decision.confidence,
                "routing_role": decision.routing_role,
                "matched_layer": decision.matched_layer,
                "router_reason": decision.reason,
                "active_clauses": decision.active_clauses,
                "detected_entities": decision.detected_entities,
                "tool_scores": tool_scores_payload,
                "selected_tools": filter_result.selected_tools,
                "allowed_tools": filter_result.allowed_tools,
                "denied_tools": filter_result.denied_tools,
                "reason": filter_result.reason,
                "router_latency_ms": decision.latency_ms,
            },
        )

    async def _record_trace(
        self,
        record: TraceRecord,
        *,
        full_reply: str | None = None,
    ) -> None:
        #//- ghi trace in-memory cho /logs và lưu snapshot redis phục vụ gắn kết feedback (lỗi redis phụ không làm hỏng lượt chạy)
        self._trace_store.add(record)
        if self._trace_snapshot_store is None:
            return
        try:
            snapshot = build_trace_snapshot(record, full_reply=full_reply)
            await self._trace_snapshot_store.save_trace_snapshot(snapshot)
        except Exception:
            logger.exception(
                "failed to save trace snapshot for project=%s tenant=%s trace=%s",
                record.project_code,
                record.tenant_id,
                record.trace_id,
            )

    def _make_step(
        self,
        step_name: str,
        tools_by_id: dict[str, ToolMetadata] | None,
        status: Literal["started", "completed", "error", "blocked"],
        latency_ms: float,
        metadata: dict[str, Any] | None = None,
    ) -> TraceStep:
        #//- tạo TraceStep kèm nhãn và mô tả thân thiện từ format_step_info
        display_name, description = format_step_info(step_name, tools_by_id=tools_by_id)
        return TraceStep(
            name=step_name,
            display_name=display_name,
            description=description,
            status=status,
            latency_ms=round(latency_ms, 2),
            metadata=metadata or {},
        )

    async def run_sync(
        self,
        req: ChatRequest,
        mode: Literal["sync", "openai"] = "sync",
    ) -> ChatResponse:
        #//- thực thi đồng bộ 1 lượt chat, lọc thinking và ghi trace vào ring buffer
        started_at = time.perf_counter()
        ctx = self.build_context(req)
        steps: list[TraceStep] = []
        agent_id: str | None = req.agent_id
        tools_by_id: dict[str, ToolMetadata] | None = None

        try:
            t0 = time.perf_counter()
            agent, eco, tools_by_id = await self._resolve_agent_and_ecosystem(ctx, req.agent_id)
            agent_id = agent.id
            steps.append(
                self._make_step("resolve_agent", tools_by_id, "completed", (time.perf_counter() - t0) * 1000, {"agent_id": agent.id})
            )
            steps.append(self._route_and_filter_tools(ctx, agent, eco, tools_by_id, req.message))

            t1 = time.perf_counter()
            system_prompt = self._prompt_builder.from_agent_and_context(agent, ctx)
            runtime_time_msg = self._prompt_builder.build_runtime_time_message(ctx.timezone)
            merged_history, summary = await self._load_history_and_summary(ctx, req.history)
            llm_messages = self._build_llm_messages(
                system_prompt,
                merged_history,
                req.message,
                summary=summary,
                runtime_time_message=runtime_time_msg,
            )
            steps.append(
                self._make_step("build_prompt", tools_by_id, "completed", (time.perf_counter() - t1) * 1000, {"channel": ctx.channel})
            )

            gateway = self._require_llm_gateway()
            self._log_llm_request(ctx, mode, llm_messages)
            t2 = time.perf_counter()
            llm_res = await gateway.invoke(llm_messages, tools=None, context=ctx, feature=f"agent:{agent.id}")
            raw_reply = strip_thinking_tags(llm_res.content)
            reply = clean_voice_stream_seg(raw_reply) if ctx.channel == "voice" else raw_reply.strip()
            #//- không để lỗi ghi redis phụ làm hỏng kết quả chat đã hoàn tất
            try:
                await self._persist_turn(ctx, req, reply)
            except Exception:
                logger.exception(
                    "failed to persist sync turn for project=%s tenant=%s session=%s",
                    ctx.project_code,
                    ctx.tenant_id,
                    ctx.session_id,
                )
            steps.append(
                self._make_step(
                    "llm_invoke",
                    tools_by_id,
                    "completed",
                    (time.perf_counter() - t2) * 1000,
                    {"model": llm_res.model, "tier": llm_res.tier_name},
                )
            )

            total_ms = round((time.perf_counter() - started_at) * 1000, 2)
            self._log_llm_usage(
                ctx=ctx,
                mode=mode,
                model=llm_res.model,
                tier_name=llm_res.tier_name,
                prompt_tokens=llm_res.prompt_tokens,
                completion_tokens=llm_res.completion_tokens,
                total_tokens=llm_res.total_tokens,
                cached_tokens=llm_res.cached_tokens,
                latency_ms=total_ms,
            )
            usage = UsageSummaryDTO(
                prompt_tokens=llm_res.prompt_tokens,
                completion_tokens=llm_res.completion_tokens,
                total_tokens=llm_res.total_tokens,
                cached_tokens=llm_res.cached_tokens,
                llm_calls=1,
                model_breakdown={llm_res.model: llm_res.total_tokens} if llm_res.model else {},
            )
            if self._usage_recorder is not None:
                try:
                    await self._usage_recorder.record(
                        ctx=ctx,
                        model=llm_res.model,
                        prompt_tokens=llm_res.prompt_tokens,
                        completion_tokens=llm_res.completion_tokens,
                        total_tokens=llm_res.total_tokens,
                        cached_tokens=llm_res.cached_tokens,
                        feature=f"agent:{agent.id}",
                    )
                except Exception:
                    logger.exception(
                        "failed to record sync usage for project=%s tenant=%s session=%s",
                        ctx.project_code,
                        ctx.tenant_id,
                        ctx.session_id,
                    )
            await self._record_trace(
                TraceRecord(
                    trace_id=ctx.trace_id,
                    session_id=ctx.session_id,
                    project_code=ctx.project_code,
                    tenant_id=ctx.tenant_id,
                    channel=ctx.channel,
                    agent_id=agent.id,
                    user_id=ctx.user_id,
                    role_code=ctx.role_code,
                    mode=mode,
                    status="completed",
                    user_message=req.message[:500],
                    reply_preview=reply[:500],
                    model=llm_res.model,
                    tier_name=llm_res.tier_name,
                    total_tokens=llm_res.total_tokens,
                    latency_ms=total_ms,
                    steps=steps,
                ),
                full_reply=reply,
            )
            return ChatResponse(
                reply=reply,
                trace_id=ctx.trace_id,
                session_id=ctx.session_id,
                project_code=ctx.project_code,
                tenant_id=ctx.tenant_id,
                agent_id=agent.id,
                model=llm_res.model,
                tier_name=llm_res.tier_name,
                usage=usage,
                steps=steps,
            )
        except ForbiddenError as exc:
            await self._record_trace(
                TraceRecord(
                    trace_id=ctx.trace_id,
                    session_id=ctx.session_id,
                    project_code=ctx.project_code,
                    tenant_id=ctx.tenant_id,
                    channel=ctx.channel,
                    agent_id=agent_id,
                    user_id=ctx.user_id,
                    role_code=ctx.role_code,
                    mode=mode,
                    status="forbidden",
                    user_message=req.message[:500],
                    latency_ms=round((time.perf_counter() - started_at) * 1000, 2),
                    error=exc.message,
                    steps=steps,
                )
            )
            raise
        except Exception as exc:
            await self._record_trace(
                TraceRecord(
                    trace_id=ctx.trace_id,
                    session_id=ctx.session_id,
                    project_code=ctx.project_code,
                    tenant_id=ctx.tenant_id,
                    channel=ctx.channel,
                    agent_id=agent_id,
                    user_id=ctx.user_id,
                    role_code=ctx.role_code,
                    mode=mode,
                    status="error",
                    user_message=req.message[:500],
                    latency_ms=round((time.perf_counter() - started_at) * 1000, 2),
                    error=str(exc),
                    steps=steps,
                )
            )
            raise

    async def run_stream(
        self,
        req: ChatRequest,
        mode: Literal["stream", "openai_stream"] = "stream",
    ) -> AsyncIterator[StreamEvent]:
        #//- stream phản hồi qua sse, lọc thinking real-time và ghi trace khi hoàn tất
        started_at = time.perf_counter()
        ctx = self.build_context(req)
        steps: list[TraceStep] = []
        collected: list[str] = []
        agent_id: str | None = req.agent_id
        model = ""
        tier_name = ""

        #//- ghi trace ngay cả khi lỗi sớm trước lúc phát event meta (403/404/config error)
        try:
            t0 = time.perf_counter()
            agent, eco, tools_by_id = await self._resolve_agent_and_ecosystem(ctx, req.agent_id)
            agent_id = agent.id
            steps.append(
                self._make_step("resolve_agent", tools_by_id, "completed", (time.perf_counter() - t0) * 1000, {"agent_id": agent.id})
            )
            steps.append(self._route_and_filter_tools(ctx, agent, eco, tools_by_id, req.message))

            t1 = time.perf_counter()
            system_prompt = self._prompt_builder.from_agent_and_context(agent, ctx)
            runtime_time_msg = self._prompt_builder.build_runtime_time_message(ctx.timezone)
            merged_history, summary = await self._load_history_and_summary(ctx, req.history)
            llm_messages = self._build_llm_messages(
                system_prompt,
                merged_history,
                req.message,
                summary=summary,
                runtime_time_message=runtime_time_msg,
            )
            steps.append(
                self._make_step("build_prompt", tools_by_id, "completed", (time.perf_counter() - t1) * 1000, {"channel": ctx.channel})
            )

            gateway = self._require_llm_gateway()
        except ForbiddenError as exc:
            await self._record_trace(
                TraceRecord(
                    trace_id=ctx.trace_id,
                    session_id=ctx.session_id,
                    project_code=ctx.project_code,
                    tenant_id=ctx.tenant_id,
                    channel=ctx.channel,
                    agent_id=agent_id,
                    user_id=ctx.user_id,
                    role_code=ctx.role_code,
                    mode=mode,
                    status="forbidden",
                    user_message=req.message[:500],
                    latency_ms=round((time.perf_counter() - started_at) * 1000, 2),
                    error=exc.message,
                    steps=steps,
                )
            )
            raise
        except Exception as exc:
            await self._record_trace(
                TraceRecord(
                    trace_id=ctx.trace_id,
                    session_id=ctx.session_id,
                    project_code=ctx.project_code,
                    tenant_id=ctx.tenant_id,
                    channel=ctx.channel,
                    agent_id=agent_id,
                    user_id=ctx.user_id,
                    role_code=ctx.role_code,
                    mode=mode,
                    status="error",
                    user_message=req.message[:500],
                    latency_ms=round((time.perf_counter() - started_at) * 1000, 2),
                    error=str(exc),
                    steps=steps,
                )
            )
            raise

        yield StreamEvent(
            event="meta",
            data={
                "trace_id": ctx.trace_id,
                "session_id": ctx.session_id,
                "project_code": ctx.project_code,
                "tenant_id": ctx.tenant_id,
                "agent_id": agent.id,
                "channel": ctx.channel,
            },
        )

        redactor = RedactedThinkingBuffer()
        voice_buf = _VoiceSentenceBuffer() if ctx.channel == "voice" else None
        prompt_tokens = 0
        completion_tokens = 0
        total_tokens = 0
        cached_tokens = 0
        t2 = time.perf_counter()

        try:
            self._log_llm_request(ctx, mode, llm_messages)
            async for chunk in gateway.stream(llm_messages, tools=None, context=ctx, feature=f"agent:{agent.id}"):
                if chunk.model:
                    model = chunk.model
                if chunk.tier_name:
                    tier_name = chunk.tier_name
                if chunk.prompt_tokens or chunk.completion_tokens or chunk.total_tokens or chunk.cached_tokens:
                    prompt_tokens = chunk.prompt_tokens
                    completion_tokens = chunk.completion_tokens
                    total_tokens = chunk.total_tokens or (prompt_tokens + completion_tokens)
                    cached_tokens = chunk.cached_tokens
                if chunk.delta:
                    safe_text = redactor.feed(chunk.delta)
                    if voice_buf is not None:
                        safe_text = voice_buf.feed(safe_text)
                    if safe_text:
                        collected.append(safe_text)
                        yield StreamEvent(event="delta", data={"delta": safe_text})

            tail = redactor.flush()
            if voice_buf is not None:
                tail = voice_buf.feed(tail) + voice_buf.flush()
            if tail:
                collected.append(tail)
                yield StreamEvent(event="delta", data={"delta": tail})

            steps.append(
                self._make_step(
                    "llm_stream",
                    tools_by_id,
                    "completed",
                    (time.perf_counter() - t2) * 1000,
                    {"model": model, "tier": tier_name},
                )
            )
            full_reply = "".join(collected).strip()
            #//- không để lỗi ghi redis phụ làm biến lượt trả lời đã stream xong thành event error
            try:
                await self._persist_turn(ctx, req, full_reply)
            except Exception:
                logger.exception(
                    "failed to persist stream turn for project=%s tenant=%s session=%s",
                    ctx.project_code,
                    ctx.tenant_id,
                    ctx.session_id,
                )
            total_ms = round((time.perf_counter() - started_at) * 1000, 2)
            self._log_llm_usage(
                ctx=ctx,
                mode=mode,
                model=model,
                tier_name=tier_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                cached_tokens=cached_tokens,
                latency_ms=total_ms,
            )
            usage = UsageSummaryDTO(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                cached_tokens=cached_tokens,
                llm_calls=1,
                model_breakdown={model: total_tokens} if model else {},
            )
            if self._usage_recorder is not None:
                try:
                    await self._usage_recorder.record(
                        ctx=ctx,
                        model=model,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=total_tokens,
                        cached_tokens=cached_tokens,
                        feature=f"agent:{agent.id}",
                    )
                except Exception:
                    logger.exception(
                        "failed to record stream usage for project=%s tenant=%s session=%s",
                        ctx.project_code,
                        ctx.tenant_id,
                        ctx.session_id,
                    )
            await self._record_trace(
                TraceRecord(
                    trace_id=ctx.trace_id,
                    session_id=ctx.session_id,
                    project_code=ctx.project_code,
                    tenant_id=ctx.tenant_id,
                    channel=ctx.channel,
                    agent_id=agent.id,
                    user_id=ctx.user_id,
                    role_code=ctx.role_code,
                    mode=mode,
                    status="completed",
                    user_message=req.message[:500],
                    reply_preview=full_reply[:500],
                    model=model,
                    tier_name=tier_name,
                    total_tokens=total_tokens,
                    latency_ms=total_ms,
                    steps=steps,
                ),
                full_reply=full_reply,
            )
            yield StreamEvent(
                event="done",
                data={
                    "trace_id": ctx.trace_id,
                    "session_id": ctx.session_id,
                    "agent_id": agent.id,
                    "model": model,
                    "tier_name": tier_name,
                    "reply": full_reply,
                    "usage": usage.model_dump(),
                    "steps": [step.model_dump() for step in steps],
                },
            )
        except Exception as exc:
            steps.append(
                self._make_step("llm_stream", tools_by_id, "error", (time.perf_counter() - t2) * 1000, {"error": str(exc)})
            )
            await self._record_trace(
                TraceRecord(
                    trace_id=ctx.trace_id,
                    session_id=ctx.session_id,
                    project_code=ctx.project_code,
                    tenant_id=ctx.tenant_id,
                    channel=ctx.channel,
                    agent_id=agent.id,
                    user_id=ctx.user_id,
                    role_code=ctx.role_code,
                    mode=mode,
                    status="error",
                    user_message=req.message[:500],
                    latency_ms=round((time.perf_counter() - started_at) * 1000, 2),
                    error=str(exc),
                    steps=steps,
                )
            )
            yield StreamEvent(event="error", data={"trace_id": ctx.trace_id, "message": str(exc)})
