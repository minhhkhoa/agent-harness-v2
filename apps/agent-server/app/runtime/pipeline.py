#//- lõi thực thi duy nhất dùng chung cho sync chat, sse stream và openai-compatible api
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any, Literal

from app.analytics.usage_store import UsageRecorder
from app.authz.rbac import authorize_agent, authorize_tool_decision, filter_allowed_agents
from app.core.context import ExecutionContext
from app.core.errors import ConfigError, ForbiddenError, NotFoundError
from app.core.registry import RedisRegistry
from app.core.schemas import AgentMetadata, EcosystemResponse, RolePolicy, ToolMetadata
from app.feedback.schemas import TraceSnapshotStore, build_trace_snapshot
from app.llm.contract import LLMGateway
from app.memory.contract import MemoryMessage, MemoryProvider
from app.observability.logging_config import enter_log_context, reset_log_context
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
from app.routing.schemas import RoutingDecision
from app.routing.tool_filter import DynamicToolFilter
from app.runtime.graph_builder import KnowledgeRetrieverFn, build_agent_graph
from app.runtime.graph_schemas import AgentGraphState, PendingApproval, StructuredHandoff
from app.runtime.handoff import compress_tool_output
from app.runtime.hitl import (
    RedisApprovalStore,
    ToolRunnerFn,
    format_pending_approval_message,
    make_hitl_tool_runner,
)
from app.runtime.schemas import (
    ChatMessage,
    ChatRequest,
    ChatResponse,
    StreamEvent,
    UsageSummaryDTO,
)
from app.runtime.target_resolver import resolve_target
from app.tools.builtin.executor import get_builtin_tool_contracts
from app.tools.contract import ToolContract, ToolResult

#//- dấu câu kết thúc cụm để gom text trước khi làm sạch voice tts (tránh mất khoảng trắng từng token)
_VOICE_BOUNDARY_CHARS = (".", "!", "?", ";", ":", "\n")
#//- các câu xác nhận ngắn cần nối thêm câu user trước đó khi chấm điểm bm25 để tránh rớt tool
_SHORT_CONFIRM_TERMS = frozenset({"đồng ý", "dong y", "ok", "okay", "oke", "xác nhận", "xac nhan", "có", "co", "ừ", "uh", "tiếp tục", "tiep tuc", "làm đi", "thực hiện"})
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


class _UsageCollectingGateway:
    #//- bọc llm gateway trong phạm vi 1 lượt chạy để cộng dồn token của supervisor và mọi worker
    def __init__(self, inner: LLMGateway) -> None:
        self._inner = inner
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.cached_tokens = 0
        self.llm_calls = 0
        self.model = ""
        self.tier_name = ""
        self.model_breakdown: dict[str, int] = {}
        self.calls: list[dict[str, Any]] = []

    async def invoke(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> Any:
        #//- gọi gateway gốc, cộng dồn token và lưu chi tiết từng lượt invoke cho tab logs
        t0 = time.perf_counter()
        res = await self._inner.invoke(messages, tools=tools, context=context, feature=feature)
        duration_ms = round((time.perf_counter() - t0) * 1000, 1)
        call_total = res.total_tokens or (res.prompt_tokens + res.completion_tokens)
        self.prompt_tokens += res.prompt_tokens
        self.completion_tokens += res.completion_tokens
        self.total_tokens += call_total
        self.cached_tokens += res.cached_tokens
        self.llm_calls += 1
        if res.model:
            self.model = res.model
            self.model_breakdown[res.model] = self.model_breakdown.get(res.model, 0) + call_total
        if res.tier_name:
            self.tier_name = res.tier_name
        tool_names = [
            str((t.get("function") or {}).get("name") or "")
            for t in (tools or [])
            if isinstance(t, dict)
        ]
        self.calls.append(
            {
                "call_index": self.llm_calls,
                "caller": feature or "default",
                "model": res.model or "",
                "tier_name": res.tier_name or "",
                "mode": "invoke",
                "input_tokens": res.prompt_tokens,
                "output_tokens": res.completion_tokens,
                "cached_tokens": res.cached_tokens,
                "total_tokens": call_total,
                "duration_ms": duration_ms,
                "input_summary": {
                    "messages_count": len(messages),
                    "tools": [n for n in tool_names if n],
                    "messages": [
                        {
                            "role": str(m.get("role") or ""),
                            "content": str(m.get("content") or "")[:600],
                        }
                        for m in messages[-6:]
                    ],
                },
                "output_summary": {
                    "text": (res.content or "")[:800],
                    "tool_calls": [
                        {"name": tc.name, "arguments": tc.arguments}
                        for tc in (res.tool_calls or [])
                    ],
                },
            }
        )
        return res

    def stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        context: ExecutionContext,
        feature: str = "default",
    ) -> Any:
        #//- chuyển tiếp nguyên vẹn stream của gateway gốc
        return self._inner.stream(messages, tools=tools, context=context, feature=feature)

    def to_usage_summary(self) -> UsageSummaryDTO:
        #//- xuất UsageSummaryDTO đã cộng dồn cho toàn bộ lượt chạy
        return UsageSummaryDTO(
            prompt_tokens=self.prompt_tokens,
            completion_tokens=self.completion_tokens,
            total_tokens=self.total_tokens,
            cached_tokens=self.cached_tokens,
            llm_calls=self.llm_calls,
            model_breakdown=dict(self.model_breakdown),
        )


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
        tool_runner: ToolRunnerFn | None = None,
        approval_store: RedisApprovalStore | None = None,
        knowledge_retriever: KnowledgeRetrieverFn | None = None,
    ) -> None:
        self._registry = registry
        self._llm_gateway = llm_gateway
        self._prompt_builder = prompt_builder or PromptBuilder()
        self._trace_store = trace_store or InMemoryTraceStore()
        self._memory = memory_provider
        self._usage_recorder = usage_recorder
        self._tool_filter = tool_filter or DynamicToolFilter()
        self._trace_snapshot_store = trace_snapshot_store
        self._tool_runner = tool_runner
        self._approval_store = approval_store
        self._knowledge_retriever = knowledge_retriever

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

    def _merge_agent_tool_contracts(
        self,
        ctx: ExecutionContext,
        agent: AgentMetadata,
        tools_by_id: dict[str, ToolMetadata],
    ) -> dict[str, ToolContract]:
        #//- nạp mặc định các built-in tools rồi phủ tool của agent trên redis (trùng tên thì redis thắng)
        merged_by_name: dict[str, ToolContract] = {
            contract.name: contract for contract in get_builtin_tool_contracts()
        }
        for tid in agent.tool_ids:
            if tid in tools_by_id:
                contract = ToolContract.from_metadata(tools_by_id[tid], project_code=ctx.project_code)
                merged_by_name[contract.name] = contract
        return merged_by_name

    def _build_agent_inventory(
        self,
        ctx: ExecutionContext,
        accessible_agents: list[AgentMetadata],
        tools_by_id: dict[str, ToolMetadata],
    ) -> list[dict[str, Any]]:
        #//- xuất danh sách agent và công cụ được nạp trong phiên để hiển thị ở tab agents & tools trên /logs
        inventory: list[dict[str, Any]] = []
        for ag in accessible_agents:
            contracts = self._merge_agent_tool_contracts(ctx, ag, tools_by_id)
            inventory.append(
                {
                    "id": ag.id,
                    "name": ag.name or ag.id,
                    "description": ag.description or "",
                    "is_active": ag.is_active,
                    "tools": [
                        {
                            "name": c.name,
                            "description": c.description or "",
                            "access_level": c.access_level,
                            "source": c.source,
                        }
                        for c in contracts.values()
                    ],
                }
            )
        return inventory

    def _default_tool_runner(self) -> ToolRunnerFn:
        #//- trả về tool_runner đã inject hoặc runner an toàn báo chưa gắn executor
        if self._tool_runner is not None:
            return self._tool_runner

        async def _missing_runner(
            tool_name: str,
            _args: dict[str, Any],
            _ctx: ExecutionContext,
        ) -> ToolResult:
            return ToolResult(
                ok=False,
                tool_name=tool_name,
                error=f"tool runner is not configured for '{tool_name}'",
                error_kind="execution_error",
            )

        return _missing_runner

    async def _run_db_worker(
        self,
        *,
        gateway: LLMGateway,
        base_tool_runner: ToolRunnerFn,
        tools_by_id: dict[str, ToolMetadata],
        target_agent: AgentMetadata,
        task: str,
        approved_tools: list[str],
        run_ctx: ExecutionContext,
        llm_holder: dict[str, Any],
        role_policy: RolePolicy | None = None,
        conversation_history: list[ChatMessage] | None = None,
        conversation_summary: str | None = None,
        pre_rag_context: str | None = None,
    ) -> StructuredHandoff:
        #//- thực thi 1 db worker cô lập dùng chung cho cả run_sync và run_stream (bọc sẵn chốt hitl)
        worker_tools = self._merge_agent_tool_contracts(run_ctx, target_agent, tools_by_id)
        #//- nếu lean supervisor không chỉ định selected_tools thì lọc động theo intent/bm25 + rbac đúng trên tập tool của agent đích
        effective_tool_names: list[str]
        if approved_tools:
            effective_tool_names = [name for name in approved_tools if name in worker_tools]
        else:
            _worker_decision, worker_filter = self._tool_filter.filter(
                task,
                ctx=run_ctx,
                tools=list(worker_tools.values()),
                role_policy=role_policy,
            )
            effective_tool_names = [
                name
                for name in worker_filter.selected_tools
                if name in worker_tools
                and authorize_tool_decision(run_ctx, worker_tools[name], role_policy).allowed
            ]
        captured: list[PendingApproval] = []
        hitl_runner = make_hitl_tool_runner(
            base_tool_runner,
            tools_by_name=worker_tools,
            approval_store=self._approval_store,
            trace_id=run_ctx.trace_id,
            agent_id=target_agent.id,
            captured_approvals=captured,
        )
        worker_prompt = self._prompt_builder.from_agent_and_context(target_agent, run_ctx)
        if pre_rag_context and pre_rag_context.strip():
            worker_prompt = (
                f"{worker_prompt}\n\n[Tri thức tự động nạp từ Pre-RAG]:\n"
                f"{pre_rag_context.strip()}"
            )
        selected_schemas = [
            {
                "type": "function",
                "function": {
                    "name": worker_tools[name].name,
                    "description": worker_tools[name].description,
                    "parameters": worker_tools[name].input_schema,
                },
            }
            for name in effective_tool_names
        ]
        logger.info(
            "[db_worker_start] trace=%s agent=%s allowed_tools=%s task=%s",
            run_ctx.trace_id,
            target_agent.id,
            effective_tool_names,
            task[:200],
        )
        #//- dùng đúng cửa sổ lịch sử từ memory provider (single source of truth), không tự cắt ngắn gây mất ngữ cảnh
        base_msgs: list[dict[str, Any]] = self._build_llm_messages(
            worker_prompt,
            list(conversation_history or []),
            task,
            summary=conversation_summary,
        )
        llm_out = await gateway.invoke(
            base_msgs,
            tools=selected_schemas or None,
            context=run_ctx,
            feature=f"worker:{target_agent.id}",
        )
        llm_holder["res"] = llm_out
        if not llm_out.tool_calls:
            logger.info(
                "[db_worker_reply] trace=%s agent=%s tool_called=none reply=%s",
                run_ctx.trace_id,
                target_agent.id,
                llm_out.content[:200].replace("\n", " "),
            )
            return StructuredHandoff(
                from_agent="supervisor",
                to_agent=target_agent.id,
                task=task,
                result_summary=compress_tool_output(llm_out.content, max_chars=2000),
                status="success",
                selected_tools=effective_tool_names,
            )
        tc = llm_out.tool_calls[0]
        #//- chặn thêm 1 lớp nếu llm tự bịa tên tool ngoài danh sách rbac đã cấp
        if tc.name not in effective_tool_names:
            logger.warning(
                "[tool_denied] trace=%s agent=%s tool=%s reason=not_in_effective_tools",
                run_ctx.trace_id,
                target_agent.id,
                tc.name,
            )
            return StructuredHandoff(
                from_agent="supervisor",
                to_agent=target_agent.id,
                task=task,
                status="denied",
                selected_tools=[tc.name],
                error=f"tool '{tc.name}' is not allowed for current role",
            )
        logger.info(
            "[tool_call] trace=%s agent=%s tool=%s args=%s",
            run_ctx.trace_id,
            target_agent.id,
            tc.name,
            tc.arguments,
        )
        t_tool = time.perf_counter()
        tool_res = await hitl_runner(tc.name, tc.arguments, run_ctx)
        tool_ms = (time.perf_counter() - t_tool) * 1000
        if captured:
            pending = captured[-1]
            logger.info(
                "[hitl_pause] trace=%s agent=%s tool=%s approval_id=%s args=%s",
                run_ctx.trace_id,
                target_agent.id,
                tc.name,
                pending.approval_id,
                pending.tool_arguments,
            )
            return StructuredHandoff(
                from_agent="supervisor",
                to_agent=target_agent.id,
                task=task,
                status="pending_approval",
                selected_tools=[tc.name],
                error=tool_res.error,
                metadata={"pending_approval": pending.model_dump()},
            )
        if not tool_res.ok:
            logger.warning(
                "[tool_result] trace=%s agent=%s tool=%s ok=false latency=%.1fms error=%s",
                run_ctx.trace_id,
                target_agent.id,
                tc.name,
                tool_ms,
                tool_res.error or tool_res.error_kind,
            )
            return StructuredHandoff(
                from_agent="supervisor",
                to_agent=target_agent.id,
                task=task,
                status="error",
                selected_tools=[tc.name],
                error=compress_tool_output(tool_res.error or tool_res.error_kind, max_chars=500),
            )
        compressed = compress_tool_output(tool_res.output, max_chars=2000)
        logger.info(
            "[tool_result] trace=%s agent=%s tool=%s ok=true latency=%.1fms output=%s",
            run_ctx.trace_id,
            target_agent.id,
            tc.name,
            tool_ms,
            compressed[:300],
        )
        #//- gọi llm tổng hợp 1 lần cuối từ kết quả tool thật để trả lời tự nhiên cho người dùng
        synth_msgs = list(base_msgs)
        synth_msgs.append(
            {
                "role": "assistant",
                "content": llm_out.content or "",
                "tool_calls": [
                    {
                        "id": tc.id or f"call_{tc.name}",
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                        },
                    }
                ],
            }
        )
        synth_msgs.append(
            {
                "role": "tool",
                "tool_call_id": tc.id or f"call_{tc.name}",
                "name": tc.name,
                "content": compressed,
            }
        )
        synth_out = await gateway.invoke(
            synth_msgs,
            tools=None,
            context=run_ctx,
            feature=f"worker:{target_agent.id}",
        )
        llm_holder["res"] = synth_out
        return StructuredHandoff(
            from_agent="supervisor",
            to_agent=target_agent.id,
            task=task,
            result_summary=compress_tool_output(synth_out.content or compressed, max_chars=2000),
            status="success",
            selected_tools=[tc.name],
        )

    @staticmethod
    def _build_routing_query(current_message: str, history: list[ChatMessage]) -> str:
        #//- nếu câu hiện tại chỉ là lời xác nhận ngắn thì ghép thêm câu user gần nhất để bm25 không rớt tool đích
        cleaned = current_message.strip()
        normalized = cleaned.lower().rstrip(".!?, ")
        if normalized in _SHORT_CONFIRM_TERMS:
            for item in reversed(history):
                if item.role == "user" and item.content.strip():
                    return f"{item.content.strip()} {cleaned}"
        return cleaned

    def _route_and_filter_tools(
        self,
        ctx: ExecutionContext,
        agent: AgentMetadata,
        ecosystem: EcosystemResponse,
        tools_by_id: dict[str, ToolMetadata],
        query: str,
    ) -> tuple[TraceStep, RoutingDecision, dict[str, ToolContract]]:
        #//- lọc rbac tầng tool và phân loại intent động trên chính tập tool gắn cho agent
        t0 = time.perf_counter()
        merged_by_name = self._merge_agent_tool_contracts(ctx, agent, tools_by_id)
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
        step = self._make_step(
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
        return step, decision, merged_by_name

    @staticmethod
    def _resolve_effective_agent_id(
        default_agent_id: str,
        graph_mode: str,
        handoffs: list[StructuredHandoff],
    ) -> str:
        #//- trả đúng agent thực tế đã xử lý (supervisor khi trả thẳng, worker cuối khi có handoff)
        if graph_mode != "virtual_team":
            return default_agent_id
        for handoff in reversed(handoffs):
            target = (handoff.to_agent or "").strip()
            if target:
                return target
        return "supervisor"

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

    def _summarize_handoffs(self, handoffs: list[StructuredHandoff]) -> list[dict[str, Any]]:
        #//- rút gọn danh sách handoff để hiển thị rõ trên trace và playground/logs
        return [
            {
                "from_agent": h.from_agent,
                "to_agent": h.to_agent,
                "status": h.status,
                "selected_tools": list(h.selected_tools),
                "error": h.error,
            }
            for h in handoffs
        ]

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
        log_token = enter_log_context(
            project_code=ctx.project_code,
            tenant_id=ctx.tenant_id,
            role_code=ctx.role_code,
            session_id=ctx.session_id,
            user_id=ctx.user_id,
            trace_id=ctx.trace_id,
        )
        steps: list[TraceStep] = []
        agent_id: str | None = req.agent_id
        tools_by_id: dict[str, ToolMetadata] | None = None

        logger.info("[user_input] mode=%s msg=%s", mode, req.message[:200])
        try:
            t0 = time.perf_counter()
            agent, eco, tools_by_id = await self._resolve_agent_and_ecosystem(ctx, req.agent_id)
            agent_id = agent.id
            steps.append(
                self._make_step("resolve_agent", tools_by_id, "completed", (time.perf_counter() - t0) * 1000, {"agent_id": agent.id})
            )
            merged_history, summary = await self._load_history_and_summary(ctx, req.history)
            routing_query = self._build_routing_query(req.message, merged_history)
            routing_step, routing_decision, merged_tools = self._route_and_filter_tools(
                ctx, agent, eco, tools_by_id, routing_query
            )
            steps.append(routing_step)
            accessible_agents = filter_allowed_agents(ctx, eco.agents, eco.role_policy)
            target_resolution = resolve_target(
                accessible_agents=accessible_agents,
                requested_agent_id=req.agent_id,
                routing_decision=routing_decision,
                default_agent_id=agent.id,
            )

            t1 = time.perf_counter()
            system_prompt = self._prompt_builder.from_agent_and_context(agent, ctx)
            runtime_time_msg = self._prompt_builder.build_runtime_time_message(ctx.timezone)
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

            #//- bọc gateway để cộng dồn token của toàn bộ supervisor + virtual/db worker trong lượt chạy
            meter = _UsageCollectingGateway(gateway)
            base_tool_runner = self._default_tool_runner()
            direct_selected_tools = list(routing_step.metadata.get("selected_tools") or [])
            direct_handoffs_holder: list[StructuredHandoff] = []
            direct_pending_holder: list[PendingApproval] = []

            async def _direct_agent_runner(
                target_agent: AgentMetadata,
                state: AgentGraphState,
                run_ctx: ExecutionContext,
            ) -> str:
                #//- đọc ngữ cảnh pre-rag (nếu có) và tái sử dụng _run_db_worker khi direct_agent có tool khớp
                raw_pre_rag = state.get("pre_rag_context")
                pre_rag = raw_pre_rag.strip() if isinstance(raw_pre_rag, str) and raw_pre_rag.strip() else None
                if self._tool_runner is not None and direct_selected_tools:
                    handoff = await self._run_db_worker(
                        gateway=meter,
                        base_tool_runner=base_tool_runner,
                        tools_by_id=tools_by_id,
                        target_agent=target_agent,
                        task=req.message,
                        approved_tools=direct_selected_tools,
                        run_ctx=run_ctx,
                        llm_holder={},
                        role_policy=eco.role_policy,
                        conversation_history=merged_history,
                        conversation_summary=summary,
                        pre_rag_context=pre_rag,
                    )
                    direct_handoffs_holder.append(handoff)
                    if handoff.status == "pending_approval":
                        raw_p = handoff.metadata.get("pending_approval")
                        if isinstance(raw_p, dict):
                            p = PendingApproval.model_validate(raw_p)
                            direct_pending_holder.append(p)
                            return format_pending_approval_message(p)
                    if handoff.status == "error":
                        return f"Không thể hoàn tất yêu cầu: {handoff.error or 'lỗi xử lý'}."
                    if handoff.status == "denied":
                        return f"Không đủ quyền thực hiện thao tác: {handoff.error or 'denied'}."
                    return handoff.result_summary
                direct_messages = list(llm_messages)
                if pre_rag:
                    if direct_messages and direct_messages[0].get("role") == "system":
                        direct_messages[0] = {
                            "role": "system",
                            "content": f"{direct_messages[0].get('content', '')}\n\n[Tri thức tự động nạp từ Pre-RAG]:\n{pre_rag}",
                        }
                    else:
                        direct_messages.insert(
                            0,
                            {
                                "role": "system",
                                "content": f"[Tri thức tự động nạp từ Pre-RAG]:\n{pre_rag}",
                            },
                        )
                llm_out = await meter.invoke(
                    direct_messages,
                    tools=None,
                    context=run_ctx,
                    feature=f"agent:{target_agent.id}",
                )
                return llm_out.content

            async def _db_worker_runner(
                target_agent: AgentMetadata,
                task: str,
                approved_tools: list[str],
                run_ctx: ExecutionContext,
            ) -> StructuredHandoff:
                #//- tái sử dụng helper _run_db_worker để giữ 1 nguồn chân lý duy nhất
                return await self._run_db_worker(
                    gateway=meter,
                    base_tool_runner=base_tool_runner,
                    tools_by_id=tools_by_id,
                    target_agent=target_agent,
                    task=task,
                    approved_tools=approved_tools,
                    run_ctx=run_ctx,
                    llm_holder={},
                    role_policy=eco.role_policy,
                    conversation_history=merged_history,
                    conversation_summary=summary,
                )

            graph = build_agent_graph(
                ctx=ctx,
                llm_gateway=meter,
                accessible_agents=accessible_agents,
                target_resolution=target_resolution,
                tool_runner=base_tool_runner,
                direct_agent_runner=_direct_agent_runner,
                db_worker_runner=_db_worker_runner,
                knowledge_retriever=self._knowledge_retriever,
                role_policy=eco.role_policy,
                tools_by_name=merged_tools,
                approval_store=self._approval_store,
                trace_id=ctx.trace_id,
            )
            graph_out = await graph.ainvoke(
                {
                    "messages": llm_messages,
                    "user_message": req.message,
                    "routing_decision": routing_decision,
                    "target_resolution": target_resolution,
                    "handoffs": [],
                }
            )
            raw_reply = strip_thinking_tags(str(graph_out.get("final_reply") or ""))
            reply = clean_voice_stream_seg(raw_reply) if ctx.channel == "voice" else raw_reply.strip()
            prompt_tokens = meter.prompt_tokens
            completion_tokens = meter.completion_tokens
            total_tokens = meter.total_tokens
            cached_tokens = meter.cached_tokens
            model_name = meter.model
            tier_name = meter.tier_name
            handoffs = list(graph_out.get("handoffs") or []) or direct_handoffs_holder
            pending_approval = graph_out.get("pending_approval") or (
                direct_pending_holder[-1] if direct_pending_holder else None
            )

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
                    {
                        "model": model_name,
                        "tier": tier_name,
                        "graph_mode": target_resolution.mode,
                        "handoff_count": len(handoffs),
                        "handoffs": self._summarize_handoffs(handoffs),
                        "pending_approval_id": pending_approval.approval_id if pending_approval else None,
                    },
                )
            )

            total_ms = round((time.perf_counter() - started_at) * 1000, 2)
            self._log_llm_usage(
                ctx=ctx,
                mode=mode,
                model=model_name,
                tier_name=tier_name,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                cached_tokens=cached_tokens,
                latency_ms=total_ms,
            )
            usage = meter.to_usage_summary()
            if self._usage_recorder is not None:
                try:
                    await self._usage_recorder.record(
                        ctx=ctx,
                        model=model_name,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=total_tokens,
                        cached_tokens=cached_tokens,
                        feature=f"agent:{agent.id}",
                    )
                except Exception:
                    logger.exception(
                        "failed to record sync usage for project=%s tenant=%s session=%s",
                        ctx.project_code,
                        ctx.tenant_id,
                        ctx.session_id,
                    )
            effective_agent_id = self._resolve_effective_agent_id(
                agent.id, target_resolution.mode, handoffs
            )
            await self._record_trace(
                TraceRecord(
                    trace_id=ctx.trace_id,
                    session_id=ctx.session_id,
                    project_code=ctx.project_code,
                    tenant_id=ctx.tenant_id,
                    channel=ctx.channel,
                    agent_id=effective_agent_id,
                    user_id=ctx.user_id,
                    role_code=ctx.role_code,
                    mode=mode,
                    status="completed",
                    user_message=req.message[:500],
                    reply_preview=reply[:500],
                    model=model_name,
                    tier_name=tier_name,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cached_tokens=cached_tokens,
                    total_tokens=total_tokens,
                    llm_calls=usage.llm_calls,
                    handoff_count=len(handoffs),
                    tool_calls_count=sum(len(h.selected_tools) for h in handoffs),
                    has_warning=bool(pending_approval or any(h.status in ("error", "denied", "pending_approval") for h in handoffs)),
                    latency_ms=total_ms,
                    steps=steps,
                    llm_calls_detail=list(meter.calls),
                    agent_inventory=self._build_agent_inventory(ctx, accessible_agents, tools_by_id),
                ),
                full_reply=reply,
            )
            return ChatResponse(
                reply=reply,
                trace_id=ctx.trace_id,
                session_id=ctx.session_id,
                project_code=ctx.project_code,
                tenant_id=ctx.tenant_id,
                agent_id=effective_agent_id,
                model=model_name,
                tier_name=tier_name,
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
        finally:
            reset_log_context(log_token)

    async def run_stream(
        self,
        req: ChatRequest,
        mode: Literal["stream", "openai_stream"] = "stream",
    ) -> AsyncIterator[StreamEvent]:
        #//- stream phản hồi qua sse, lọc thinking real-time và ghi trace khi hoàn tất
        started_at = time.perf_counter()
        ctx = self.build_context(req)
        log_token = enter_log_context(
            project_code=ctx.project_code,
            tenant_id=ctx.tenant_id,
            role_code=ctx.role_code,
            session_id=ctx.session_id,
            user_id=ctx.user_id,
            trace_id=ctx.trace_id,
        )
        steps: list[TraceStep] = []
        collected: list[str] = []
        agent_id: str | None = req.agent_id
        model = ""
        tier_name = ""

        logger.info("[user_input] mode=%s msg=%s", mode, req.message[:200])
        #//- ghi trace ngay cả khi lỗi sớm trước lúc phát event meta (403/404/config error)
        try:
            t0 = time.perf_counter()
            agent, eco, tools_by_id = await self._resolve_agent_and_ecosystem(ctx, req.agent_id)
            agent_id = agent.id
            steps.append(
                self._make_step("resolve_agent", tools_by_id, "completed", (time.perf_counter() - t0) * 1000, {"agent_id": agent.id})
            )
            merged_history, summary = await self._load_history_and_summary(ctx, req.history)
            routing_query = self._build_routing_query(req.message, merged_history)
            routing_step, routing_decision, merged_tools = self._route_and_filter_tools(
                ctx, agent, eco, tools_by_id, routing_query
            )
            steps.append(routing_step)
            accessible_agents = filter_allowed_agents(ctx, eco.agents, eco.role_policy)
            target_resolution = resolve_target(
                accessible_agents=accessible_agents,
                requested_agent_id=req.agent_id,
                routing_decision=routing_decision,
                default_agent_id=agent.id,
            )

            t1 = time.perf_counter()
            system_prompt = self._prompt_builder.from_agent_and_context(agent, ctx)
            runtime_time_msg = self._prompt_builder.build_runtime_time_message(ctx.timezone)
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
        model_breakdown: dict[str, int] = {}
        llm_calls = 1
        stream_llm_calls_detail: list[dict[str, Any]] = []
        stream_handoffs: list[StructuredHandoff] = []
        stream_pending_approval: PendingApproval | None = None
        t2 = time.perf_counter()

        try:
            self._log_llm_request(ctx, mode, llm_messages)
            direct_selected_tools = list(routing_step.metadata.get("selected_tools") or [])
            if target_resolution.mode == "virtual_team":
                #//- nhánh multi-agent chạy qua cùng StateGraph và cộng dồn token supervisor + worker
                meter = _UsageCollectingGateway(gateway)
                base_tool_runner = self._default_tool_runner()

                async def _unused_direct_runner(
                    target_agent: AgentMetadata,
                    _state: AgentGraphState,
                    run_ctx: ExecutionContext,
                ) -> str:
                    llm_out = await meter.invoke(
                        llm_messages,
                        tools=None,
                        context=run_ctx,
                        feature=f"agent:{target_agent.id}",
                    )
                    return llm_out.content

                async def _stream_db_worker_runner(
                    target_agent: AgentMetadata,
                    task: str,
                    approved_tools: list[str],
                    run_ctx: ExecutionContext,
                ) -> StructuredHandoff:
                    #//- tái sử dụng helper _run_db_worker để đồng nhất logic với run_sync
                    return await self._run_db_worker(
                        gateway=meter,
                        base_tool_runner=base_tool_runner,
                        tools_by_id=tools_by_id,
                        target_agent=target_agent,
                        task=task,
                        approved_tools=approved_tools,
                        run_ctx=run_ctx,
                        llm_holder={},
                        role_policy=eco.role_policy,
                    )

                graph = build_agent_graph(
                    ctx=ctx,
                    llm_gateway=meter,
                    accessible_agents=accessible_agents,
                    target_resolution=target_resolution,
                    tool_runner=base_tool_runner,
                    direct_agent_runner=_unused_direct_runner,
                    db_worker_runner=_stream_db_worker_runner,
                    knowledge_retriever=self._knowledge_retriever,
                    role_policy=eco.role_policy,
                    tools_by_name=merged_tools,
                    approval_store=self._approval_store,
                    trace_id=ctx.trace_id,
                )
                graph_out = await graph.ainvoke(
                    {
                        "messages": llm_messages,
                        "user_message": req.message,
                        "routing_decision": routing_decision,
                        "target_resolution": target_resolution,
                        "handoffs": [],
                    }
                )
                graph_reply = str(graph_out.get("final_reply") or "")
                stream_handoffs = list(graph_out.get("handoffs") or [])
                stream_pending_approval = graph_out.get("pending_approval")
                model = meter.model
                tier_name = meter.tier_name
                prompt_tokens = meter.prompt_tokens
                completion_tokens = meter.completion_tokens
                total_tokens = meter.total_tokens
                cached_tokens = meter.cached_tokens
                model_breakdown = dict(meter.model_breakdown)
                llm_calls = meter.llm_calls
                stream_llm_calls_detail = list(meter.calls)
                if graph_reply:
                    safe_text = redactor.feed(graph_reply)
                    if voice_buf is not None:
                        safe_text = voice_buf.feed(safe_text)
                    if safe_text:
                        collected.append(safe_text)
                        yield StreamEvent(event="delta", data={"delta": safe_text})
            elif self._tool_runner is not None and direct_selected_tools:
                #//- nhánh direct_agent có tool khớp (vd: customer tra đơn / hỏi tri thức): nạp pre-rag nếu bật rồi chạy _run_db_worker + hitl
                stream_pre_rag: str | None = None
                if not target_resolution.skip_pre_rag and self._knowledge_retriever is not None:
                    try:
                        rag_text = await self._knowledge_retriever(req.message, ctx)
                        if isinstance(rag_text, str) and rag_text.strip():
                            stream_pre_rag = rag_text.strip()
                    except Exception as exc:
                        logger.warning("[pre_rag_stream] trace=%s error=%s", ctx.trace_id, exc)
                meter = _UsageCollectingGateway(gateway)
                base_tool_runner = self._default_tool_runner()
                handoff = await self._run_db_worker(
                    gateway=meter,
                    base_tool_runner=base_tool_runner,
                    tools_by_id=tools_by_id,
                    target_agent=agent,
                    task=req.message,
                    approved_tools=direct_selected_tools,
                    run_ctx=ctx,
                    llm_holder={},
                    role_policy=eco.role_policy,
                    conversation_history=merged_history,
                    conversation_summary=summary,
                    pre_rag_context=stream_pre_rag,
                )
                stream_handoffs = [handoff]
                if handoff.status == "pending_approval":
                    raw_p = handoff.metadata.get("pending_approval")
                    if isinstance(raw_p, dict):
                        stream_pending_approval = PendingApproval.model_validate(raw_p)
                        direct_reply = format_pending_approval_message(stream_pending_approval)
                    else:
                        direct_reply = format_pending_approval_message(None)
                elif handoff.status == "error":
                    direct_reply = f"Không thể hoàn tất yêu cầu: {handoff.error or 'lỗi xử lý'}."
                elif handoff.status == "denied":
                    direct_reply = f"Không đủ quyền thực hiện thao tác: {handoff.error or 'denied'}."
                else:
                    direct_reply = handoff.result_summary
                model = meter.model
                tier_name = meter.tier_name
                prompt_tokens = meter.prompt_tokens
                completion_tokens = meter.completion_tokens
                total_tokens = meter.total_tokens
                cached_tokens = meter.cached_tokens
                model_breakdown = dict(meter.model_breakdown)
                llm_calls = meter.llm_calls
                stream_llm_calls_detail = list(meter.calls)
                if direct_reply:
                    safe_text = redactor.feed(direct_reply)
                    if voice_buf is not None:
                        safe_text = voice_buf.feed(safe_text)
                    if safe_text:
                        collected.append(safe_text)
                        yield StreamEvent(event="delta", data={"delta": safe_text})
            else:
                stream_messages = list(llm_messages)
                if not target_resolution.skip_pre_rag and self._knowledge_retriever is not None:
                    try:
                        rag_text = await self._knowledge_retriever(req.message, ctx)
                        if isinstance(rag_text, str) and rag_text.strip():
                            if stream_messages and stream_messages[0].get("role") == "system":
                                stream_messages[0] = {
                                    "role": "system",
                                    "content": f"{stream_messages[0].get('content', '')}\n\n[Tri thức tự động nạp từ Pre-RAG]:\n{rag_text.strip()}",
                                }
                            else:
                                stream_messages.insert(
                                    0,
                                    {
                                        "role": "system",
                                        "content": f"[Tri thức tự động nạp từ Pre-RAG]:\n{rag_text.strip()}",
                                    },
                                )
                    except Exception as exc:
                        logger.warning("[pre_rag_stream] trace=%s error=%s", ctx.trace_id, exc)
                async for chunk in gateway.stream(stream_messages, tools=None, context=ctx, feature=f"agent:{agent.id}"):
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
                    {
                        "model": model,
                        "tier": tier_name,
                        "graph_mode": target_resolution.mode,
                        "handoff_count": len(stream_handoffs),
                        "handoffs": self._summarize_handoffs(stream_handoffs),
                        "pending_approval_id": stream_pending_approval.approval_id if stream_pending_approval else None,
                    },
                )
            )
            full_reply = "".join(collected).strip()
            if not stream_llm_calls_detail:
                stream_llm_calls_detail = [
                    {
                        "call_index": 1,
                        "caller": f"agent:{agent.id}",
                        "model": model,
                        "tier_name": tier_name,
                        "mode": "stream",
                        "input_tokens": prompt_tokens,
                        "output_tokens": completion_tokens,
                        "cached_tokens": cached_tokens,
                        "total_tokens": total_tokens,
                        "duration_ms": round((time.perf_counter() - t2) * 1000, 1),
                        "input_summary": {
                            "messages_count": len(llm_messages),
                            "tools": [],
                            "messages": [
                                {
                                    "role": str(m.get("role") or ""),
                                    "content": str(m.get("content") or "")[:600],
                                }
                                for m in llm_messages[-6:]
                            ],
                        },
                        "output_summary": {"text": full_reply[:800], "tool_calls": []},
                    }
                ]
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
                llm_calls=llm_calls,
                model_breakdown=model_breakdown or ({model: total_tokens} if model else {}),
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
            effective_agent_id = self._resolve_effective_agent_id(
                agent.id, target_resolution.mode, stream_handoffs
            )
            await self._record_trace(
                TraceRecord(
                    trace_id=ctx.trace_id,
                    session_id=ctx.session_id,
                    project_code=ctx.project_code,
                    tenant_id=ctx.tenant_id,
                    channel=ctx.channel,
                    agent_id=effective_agent_id,
                    user_id=ctx.user_id,
                    role_code=ctx.role_code,
                    mode=mode,
                    status="completed",
                    user_message=req.message[:500],
                    reply_preview=full_reply[:500],
                    model=model,
                    tier_name=tier_name,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cached_tokens=cached_tokens,
                    total_tokens=total_tokens,
                    llm_calls=llm_calls,
                    handoff_count=len(stream_handoffs),
                    tool_calls_count=sum(len(h.selected_tools) for h in stream_handoffs),
                    has_warning=bool(stream_pending_approval or any(h.status in ("error", "denied", "pending_approval") for h in stream_handoffs)),
                    latency_ms=total_ms,
                    steps=steps,
                    llm_calls_detail=stream_llm_calls_detail,
                    agent_inventory=self._build_agent_inventory(ctx, accessible_agents, tools_by_id),
                ),
                full_reply=full_reply,
            )
            yield StreamEvent(
                event="done",
                data={
                    "trace_id": ctx.trace_id,
                    "session_id": ctx.session_id,
                    "agent_id": effective_agent_id,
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
        finally:
            reset_log_context(log_token)
