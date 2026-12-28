#//- xây dựng dynamic stategraph bằng langgraph hỗ trợ direct_agent, lean supervisor, pre-rag node và anti-loop (slice 7.4)
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.graph import END, START, StateGraph

logger = logging.getLogger(__name__)


def _preview(text: str | None, limit: int = 200) -> str:
    #//- rút gọn chuỗi log trên 1 dòng để dễ đọc trên console sse và terminal
    cleaned = str(text or "").replace("\r", "").replace("\n", " \\n ").strip()
    return cleaned if len(cleaned) <= limit else f"{cleaned[:limit]}...(+{len(cleaned) - limit})"

from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, RolePolicy
from app.llm.contract import LLMGateway
from app.runtime.graph_schemas import (
    AgentGraphState,
    PendingApproval,
    StructuredHandoff,
    TargetResolution,
)
from app.runtime.handoff import validate_handoff
from app.runtime.hitl import (
    RedisApprovalStore,
    format_pending_approval_message,
    make_hitl_tool_runner,
)
from app.runtime.virtual_workers import (
    ToolRunnerFn,
    get_virtual_worker_spec,
    run_virtual_worker,
)
from app.tools.contract import ToolContract

#//- callback nạp tri thức pre-rag (để cắm KnowledgeClient thật ở slice 8)
KnowledgeRetrieverFn = Callable[[str, ExecutionContext], Awaitable[str | None]]
#//- callback thực thi trực tiếp 1 agent db ở nhánh direct_agent
DirectAgentRunnerFn = Callable[[AgentMetadata, AgentGraphState, ExecutionContext], Awaitable[str]]
#//- callback thực thi 1 agent db như worker cô lập ở nhánh virtual_team
DbWorkerRunnerFn = Callable[
    [AgentMetadata, str, list[str], ExecutionContext],
    Awaitable[StructuredHandoff],
]

HANDOFF_TOOL_NAME = "handoff_to_agent"


def _build_handoff_tool_schema(allowed_targets: list[str]) -> dict[str, Any]:
    #//- tạo schema function calling gọn cho lean supervisor (không cho đoán tên tool để tránh bịa tool_not_found)
    return {
        "type": "function",
        "function": {
            "name": HANDOFF_TOOL_NAME,
            "description": "Chuyển giao nhiệm vụ cho 1 agent nghiệp vụ hoặc virtual worker phù hợp.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to_agent": {
                        "type": "string",
                        "description": f"ID agent hoặc tên worker đích. Hợp lệ: {', '.join(allowed_targets)}",
                    },
                    "task": {
                        "type": "string",
                        "description": "Mô tả ngắn gọn, rõ ràng nhiệm vụ cần chuyển giao.",
                    },
                },
                "required": ["to_agent", "task"],
            },
        },
    }


def _build_supervisor_system_prompt(
    db_agents: list[AgentMetadata],
    virtual_worker_names: list[str],
    pre_rag_context: str | None,
) -> str:
    #//- giữ catalog tóm tắt và áp dụng quy tắc single unified persona (không lộ hậu trường điều phối)
    lines = [
        "Bạn là Trợ lý AI đại diện DUY NHẤT tương tác trực tiếp với người dùng.",
        "",
        "Quy tắc bắt buộc:",
        "1. Không xưng là 'Supervisor', 'người điều phối' hay 'trưởng nhóm'; không nhắc tên agent nội bộ, công cụ `handoff_to_agent` hay quy trình chuyển giao hậu trường.",
        "2. Chỉ trả lời trực tiếp khi câu hỏi đơn giản (chào hỏi, làm rõ ngắn) hoặc đã đủ thông tin trong ngữ cảnh. Nếu cần tra cứu dữ liệu, nghiệp vụ chuyên sâu, tính toán, tìm web hoặc phân tích ảnh, hãy gọi ngay `handoff_to_agent`.",
        "3. Kích hoạt im lặng: khi gọi `handoff_to_agent`, không sinh câu dẫn dắt trung gian kiểu 'tôi sẽ chuyển yêu cầu...' hay 'đợi tôi kiểm tra...'.",
        "4. Trả lời đúng ngôn ngữ người dùng (khi nói tiếng Anh không xưng em/anh chị), lịch sự từ chối câu hỏi hoàn toàn ngoài phạm vi dịch vụ của dự án.",
        "5. Tuyệt đối không tự bịa số liệu, bảng giá, URL, mã xác nhận hoặc khẳng định giao dịch đã hoàn tất khi chưa có kết quả thực tế từ công cụ.",
        "",
        "Danh sách chuyên viên có thể chuyển giao:",
    ]
    for agent in db_agents:
        desc = agent.description.strip() or agent.name
        lines.append(f"- {agent.id} ({agent.name}): {desc}")
    for wname in virtual_worker_names:
        spec = get_virtual_worker_spec(wname)
        desc = spec.description if spec else wname
        lines.append(f"- {wname} (virtual worker): {desc}")

    if pre_rag_context and pre_rag_context.strip():
        lines.append("")
        lines.append("[Tri thức tự động nạp từ Pre-RAG]:")
        lines.append(pre_rag_context.strip())

    return "\n".join(lines)


def _extract_conversation_context(
    state_messages: list[dict[str, Any]] | None,
    max_history_messages: int = 0,
) -> list[dict[str, Any]]:
    #//- tách tóm tắt và các lượt hội thoại gần nhất từ state.messages (bỏ system prompt gốc và câu user cuối để tránh lặp)
    if not state_messages:
        return []
    summary_msgs: list[dict[str, Any]] = []
    dialogue_msgs: list[dict[str, Any]] = []
    for msg in state_messages:
        role = str(msg.get("role") or "")
        content = str(msg.get("content") or "")
        if not content.strip():
            continue
        if role == "system":
            if "<conversation_summary>" in content:
                summary_msgs.append({"role": "system", "content": content})
            continue
        if role in ("user", "assistant"):
            dialogue_msgs.append({"role": role, "content": content})
    #//- bỏ tin nhắn user cuối cùng vì supervisor_node sẽ gắn user_message hiện tại ở cuối mảng
    if dialogue_msgs and dialogue_msgs[-1]["role"] == "user":
        dialogue_msgs = dialogue_msgs[:-1]
    if max_history_messages > 0 and len(dialogue_msgs) > max_history_messages:
        dialogue_msgs = dialogue_msgs[-max_history_messages:]
    return [*summary_msgs, *dialogue_msgs]


def _format_handoffs_summary(handoffs: list[StructuredHandoff]) -> str:
    #//- tạo phần tóm tắt gọn các kết quả handoff để synthesize hoặc báo lỗi rõ ràng
    parts: list[str] = []
    for h in handoffs:
        if h.status == "success":
            parts.append(f"[{h.to_agent} | success]: {h.result_summary}")
        elif h.status == "denied":
            parts.append(f"[{h.to_agent} | denied]: {h.error or 'không có quyền thực hiện'}")
        elif h.status == "pending_approval":
            parts.append(f"[{h.to_agent} | pending_approval]: đang chờ người dùng phê duyệt")
        else:
            parts.append(f"[{h.to_agent} | error]: {h.error or 'lỗi xử lý ở worker'}")
    return "\n".join(parts)


def build_agent_graph(
    *,
    ctx: ExecutionContext,
    llm_gateway: LLMGateway,
    accessible_agents: list[AgentMetadata],
    target_resolution: TargetResolution,
    tool_runner: ToolRunnerFn,
    direct_agent_runner: DirectAgentRunnerFn,
    db_worker_runner: DbWorkerRunnerFn,
    knowledge_retriever: KnowledgeRetrieverFn | None = None,
    role_policy: RolePolicy | None = None,
    tools_by_name: dict[str, ToolContract] | None = None,
    approval_store: RedisApprovalStore | None = None,
    trace_id: str = "",
    max_steps: int = 2,
    disabled_tools: frozenset[str] | None = None,
) -> Any:
    #//- lắp ráp và biên dịch stategraph langgraph cho đúng 1 request theo target_resolution
    agents_by_id = {agent.id: agent for agent in accessible_agents}
    candidate_agents = [
        agents_by_id[aid]
        for aid in target_resolution.candidate_agent_ids
        if aid in agents_by_id
    ]
    virtual_workers = list(target_resolution.virtual_worker_names)
    allowed_targets = [a.id for a in candidate_agents] + virtual_workers
    effective_max_steps = max(1, int(max_steps))

    async def pre_rag_node(state: AgentGraphState) -> dict[str, Any]:
        #//- tự động nạp tri thức trước khi vào direct_agent hoặc supervisor (bỏ qua nếu skip_pre_rag=true)
        res = state.get("target_resolution") or target_resolution
        if res.skip_pre_rag or knowledge_retriever is None:
            logger.info("[pre_rag] trace=%s skip=true reason=%s", trace_id or ctx.trace_id, "skip_flag" if res.skip_pre_rag else "no_retriever")
            return {"pre_rag_context": None}
        query = (state.get("user_message") or "").strip()
        if not query:
            return {"pre_rag_context": None}
        try:
            rag_text = await knowledge_retriever(query, ctx)
            cleaned = rag_text.strip() if isinstance(rag_text, str) and rag_text.strip() else None
            logger.info("[pre_rag] trace=%s skip=false loaded_chars=%d", trace_id or ctx.trace_id, len(cleaned or ""))
            return {"pre_rag_context": cleaned}
        except Exception as exc:
            #//- lỗi pre-rag không được làm sập cả lượt chat
            logger.warning("[pre_rag] trace=%s error=%s", trace_id or ctx.trace_id, exc)
            return {"pre_rag_context": None}

    def route_after_pre_rag(state: AgentGraphState) -> str:
        #//- rẽ nhánh động sang direct_agent hoặc supervisor theo kết quả resolve_target
        res = state.get("target_resolution") or target_resolution
        return "direct_agent" if res.mode == "direct_agent" else "supervisor"

    async def direct_agent_node(state: AgentGraphState) -> dict[str, Any]:
        #//- chạy thẳng agent đã chọn không qua vòng điều phối supervisor
        res = state.get("target_resolution") or target_resolution
        agent = agents_by_id.get(res.primary_agent_id)
        if agent is None:
            return {
                "final_reply": "Không tìm thấy agent phù hợp để xử lý yêu cầu.",
                "error": f"primary agent '{res.primary_agent_id}' not found",
                "should_stop": True,
            }
        logger.info(
            "[direct_agent] trace=%s agent=%s input=%s",
            trace_id or ctx.trace_id,
            agent.id,
            _preview(state.get("user_message")),
        )
        try:
            reply = await direct_agent_runner(agent, state, ctx)
            return {
                "final_reply": reply,
                "should_stop": True,
                "turn_step_count": int(state.get("turn_step_count", 0)) + 1,
            }
        except Exception as exc:
            return {
                "final_reply": f"Đã xảy ra lỗi khi xử lý yêu cầu: {type(exc).__name__}",
                "error": f"{type(exc).__name__}: {exc}",
                "should_stop": True,
                "turn_step_count": int(state.get("turn_step_count", 0)) + 1,
            }

    async def supervisor_node(state: AgentGraphState) -> dict[str, Any]:
        #//- lean supervisor chạy single-turn flattening và handoff có kiểm tra rbac + anti-loop
        step_count = int(state.get("turn_step_count", 0))
        existing_handoffs = list(state.get("handoffs") or [])

        if state.get("should_stop") or step_count >= effective_max_steps:
            return {"should_stop": True}

        system_prompt = _build_supervisor_system_prompt(
            db_agents=candidate_agents,
            virtual_worker_names=virtual_workers,
            pre_rag_context=state.get("pre_rag_context"),
        )
        user_message = (state.get("user_message") or "").strip()
        #//- giữ tóm tắt và cửa sổ hội thoại gần nhất để supervisor không mất ngữ cảnh giữa các lượt
        recent_context = _extract_conversation_context(state.get("messages"))
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            *recent_context,
            {"role": "user", "content": user_message},
        ]
        tools = [_build_handoff_tool_schema(allowed_targets)] if allowed_targets else None
        logger.info(
            "[supervisor] trace=%s candidates=%s virtual_workers=%s input=%s",
            trace_id or ctx.trace_id,
            [a.id for a in candidate_agents],
            virtual_workers,
            _preview(user_message),
        )

        try:
            resp = await llm_gateway.invoke(
                messages=messages,
                tools=tools,
                context=ctx,
                feature="supervisor",
            )
        except Exception as exc:
            return {
                "final_reply": f"Hệ thống điều phối gặp lỗi: {type(exc).__name__}",
                "error": f"supervisor llm failed: {type(exc).__name__}: {exc}",
                "should_stop": True,
                "turn_step_count": step_count + 1,
            }

        handoff_calls = [tc for tc in resp.tool_calls if tc.name == HANDOFF_TOOL_NAME]
        if not handoff_calls:
            logger.info(
                "[supervisor_decision] trace=%s action=direct_reply reply=%s",
                trace_id or ctx.trace_id,
                _preview(resp.content),
            )
            return {
                "final_reply": resp.content,
                "should_stop": True,
                "turn_step_count": step_count + 1,
            }

        #//- anti-loop rule: mỗi lượt chỉ thực thi handoff được yêu cầu rồi chuyển thẳng sang synthesize
        call = handoff_calls[0]
        to_agent = str(call.arguments.get("to_agent") or "").strip()
        task = str(call.arguments.get("task") or user_message).strip()
        raw_selected_tools = call.arguments.get("selected_tools")
        selected_tools = (
            [str(t).strip() for t in raw_selected_tools if str(t).strip()]
            if isinstance(raw_selected_tools, list)
            else []
        )
        logger.info(
            "[supervisor_decision] trace=%s action=handoff to=%s selected_tools=%s task=%s",
            trace_id or ctx.trace_id,
            to_agent,
            selected_tools,
            _preview(task),
        )

        validation = validate_handoff(
            ctx,
            to_agent,
            agents_by_id=agents_by_id,
            role_policy=role_policy,
            selected_tools=selected_tools or None,
            tools_by_name=tools_by_name,
        )
        if not validation.allowed:
            logger.info(
                "[handoff_denied] trace=%s to=%s reason=%s denied_tools=%s",
                trace_id or ctx.trace_id,
                to_agent,
                validation.reason,
                validation.denied_tools,
            )
            denied_handoff = StructuredHandoff(
                from_agent="supervisor",
                to_agent=to_agent or "unknown",
                task=task or user_message,
                status="denied",
                selected_tools=selected_tools,
                error=validation.reason,
                metadata={"denied_tools": validation.denied_tools},
            )
            existing_handoffs.append(denied_handoff)
            return {
                "handoffs": existing_handoffs,
                "error": validation.reason,
                "should_stop": True,
                "turn_step_count": step_count + 1,
            }

        captured_approvals: list[PendingApproval] = []
        if validation.target_is_virtual:
            hitl_runner = make_hitl_tool_runner(
                tool_runner,
                tools_by_name=tools_by_name,
                approval_store=approval_store,
                trace_id=trace_id,
                agent_id=to_agent,
                captured_approvals=captured_approvals,
            )
            handoff = await run_virtual_worker(
                worker_name=to_agent,
                task=task,
                ctx=ctx,
                llm_gateway=llm_gateway,
                tool_runner=hitl_runner,
                from_agent="supervisor",
                task_context=state.get("pre_rag_context"),
                disabled_tools=disabled_tools,
            )
        else:
            target_agent = agents_by_id[to_agent]
            try:
                handoff = await db_worker_runner(target_agent, task, validation.approved_tools, ctx)
            except Exception as exc:
                handoff = StructuredHandoff(
                    from_agent="supervisor",
                    to_agent=to_agent,
                    task=task,
                    status="error",
                    selected_tools=validation.approved_tools,
                    error=f"worker exception: {type(exc).__name__}: {exc}",
                )

        #//- lấy bản ghi pending_approval nếu worker vừa tạm dừng chờ duyệt hitl
        pending_approval: PendingApproval | None = (
            captured_approvals[-1] if captured_approvals else None
        )
        if pending_approval is None and handoff.status == "pending_approval":
            raw_pending = handoff.metadata.get("pending_approval")
            if isinstance(raw_pending, dict):
                pending_approval = PendingApproval.model_validate(raw_pending)

        existing_handoffs.append(handoff)
        logger.info(
            "[handoff_result] trace=%s to=%s status=%s tools=%s error=%s summary=%s",
            trace_id or ctx.trace_id,
            handoff.to_agent,
            handoff.status,
            handoff.selected_tools,
            _preview(handoff.error) if handoff.error else "-",
            _preview(handoff.result_summary),
        )
        #//- termination rule: worker trả kết quả (thành công, lỗi 500 hoặc pending_approval) đều dừng lượt
        return {
            "handoffs": existing_handoffs,
            "pending_approval": pending_approval,
            "error": handoff.error if handoff.status in ("error", "denied") else None,
            "should_stop": True,
            "turn_step_count": step_count + 1,
        }

    def route_after_supervisor(state: AgentGraphState) -> str:
        #//- nếu supervisor đã trả thẳng final_reply và không có handoff thì kết thúc ngay
        if state.get("handoffs"):
            return "synthesize"
        return END

    async def synthesize_node(state: AgentGraphState) -> dict[str, Any]:
        #//- tổng hợp câu trả lời cuối cùng từ handoff; gặp lỗi/denied thì trả thông báo gọn ngay lập tức
        handoffs = list(state.get("handoffs") or [])
        if not handoffs:
            return {"should_stop": True}

        last = handoffs[-1]
        if last.status == "error":
            return {
                "final_reply": f"Không thể hoàn tất yêu cầu do lỗi từ '{last.to_agent}': {last.error or 'lỗi xử lý'}.",
                "should_stop": True,
            }
        if last.status == "denied":
            return {
                "final_reply": f"Không thể chuyển giao sang '{last.to_agent}' vì lý do phân quyền ({last.error or 'denied'}).",
                "should_stop": True,
            }
        if last.status == "pending_approval":
            pending = state.get("pending_approval")
            return {
                "final_reply": format_pending_approval_message(pending),
                "should_stop": True,
            }

        summary = last.result_summary.strip()
        if summary:
            return {"final_reply": summary, "should_stop": True}
        return {"final_reply": _format_handoffs_summary(handoffs), "should_stop": True}

    graph = StateGraph(AgentGraphState)
    graph.add_node("pre_rag", pre_rag_node)
    graph.add_node("direct_agent", direct_agent_node)
    graph.add_node("supervisor", supervisor_node)
    graph.add_node("synthesize", synthesize_node)

    graph.add_edge(START, "pre_rag")
    graph.add_conditional_edges(
        "pre_rag",
        route_after_pre_rag,
        {
            "direct_agent": "direct_agent",
            "supervisor": "supervisor",
        },
    )
    graph.add_edge("direct_agent", END)
    graph.add_conditional_edges(
        "supervisor",
        route_after_supervisor,
        {
            "synthesize": "synthesize",
            END: END,
        },
    )
    graph.add_edge("synthesize", END)

    return graph.compile()
