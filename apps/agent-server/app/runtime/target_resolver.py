#//- hàm thuần phân giải hướng thực thi direct_agent hoặc virtual_team từ metadata và kết quả intent router
from collections.abc import Sequence

from app.core.errors import NotFoundError
from app.core.schemas import AgentMetadata
from app.core.enums import IntentType
from app.routing.schemas import RoutingDecision
from app.runtime.graph_schemas import (
    BUILTIN_VIRTUAL_WORKERS,
    TargetResolution,
)

#//- chỉ bỏ qua pre-rag với các intent thuần hội thoại hoặc tính toán không cần tài liệu doanh nghiệp
_SKIP_PRE_RAG_INTENTS = frozenset({IntentType.CHITCHAT, IntentType.MATH, IntentType.DATE})
#//- các intent đơn giản có thể dừng ngay ở 1 node xử lý mà không cần vòng điều phối multi-agent
_DIRECT_INTENTS = frozenset({IntentType.CHITCHAT, IntentType.MATH, IntentType.DATE, IntentType.KNOWLEDGE})


def _pick_primary_agent(
    agents: list[AgentMetadata],
    default_agent_id: str | None,
) -> AgentMetadata:
    #//- ưu tiên default_agent_id nếu nằm trong danh sách hợp lệ, nếu không lấy agent đầu tiên
    if default_agent_id:
        normalized = default_agent_id.strip()
        for agent in agents:
            if agent.id == normalized:
                return agent
    return agents[0]


def _filter_workers(
    requested_workers: Sequence[str] | None,
) -> list[str]:
    #//- chuẩn hóa danh sách virtual worker built-in, loại bỏ trùng lặp, tên rỗng và tên không hợp lệ
    source = requested_workers if requested_workers is not None else BUILTIN_VIRTUAL_WORKERS
    allowed = set(BUILTIN_VIRTUAL_WORKERS)
    result: list[str] = []
    seen: set[str] = set()
    for name in source:
        clean = name.strip()
        if clean and clean in allowed and clean not in seen:
            seen.add(clean)
            result.append(clean)
    return result


def resolve_target(
    accessible_agents: Sequence[AgentMetadata],
    requested_agent_id: str | None = None,
    routing_decision: RoutingDecision | None = None,
    default_agent_id: str | None = None,
    virtual_worker_names: Sequence[str] | None = None,
) -> TargetResolution:
    #//- chọn chế độ direct_agent hoặc virtual_team dựa trên agent khả dụng, yêu cầu tường minh và intent
    active_agents = [agent for agent in accessible_agents if agent.is_active]
    if not active_agents:
        raise NotFoundError("no active accessible agents available for target resolution")

    #//- ưu tiên 1: client chỉ định thẳng agent_id -> chạy direct_agent không qua supervisor
    if requested_agent_id and requested_agent_id.strip():
        target_id = requested_agent_id.strip()
        matched = next((a for a in active_agents if a.id == target_id), None)
        if matched is None:
            raise NotFoundError(f"agent '{target_id}' is not accessible or inactive")
        intent = routing_decision.intent if routing_decision is not None else None
        return TargetResolution(
            mode="direct_agent",
            primary_agent_id=matched.id,
            candidate_agent_ids=[matched.id],
            virtual_worker_names=[],
            skip_pre_rag=bool(intent in _SKIP_PRE_RAG_INTENTS) if intent else False,
            reason=f"explicit agent_id '{matched.id}' requested",
        )

    primary = _pick_primary_agent(active_agents, default_agent_id)
    all_agent_ids = [agent.id for agent in active_agents]
    workers = _filter_workers(virtual_worker_names)

    #//- ưu tiên 2: phân tuyến theo intent từ router 3 tầng (không tốn llm)
    if routing_decision is not None:
        intent = routing_decision.intent
        skip_pre_rag = intent in _SKIP_PRE_RAG_INTENTS

        if intent in _DIRECT_INTENTS:
            return TargetResolution(
                mode="direct_agent",
                primary_agent_id=primary.id,
                candidate_agent_ids=[primary.id],
                virtual_worker_names=[],
                skip_pre_rag=skip_pre_rag,
                reason=f"intent '{intent}' handled directly without multi-agent handoff",
            )

        if intent == IntentType.IMAGE_ANALYSIS:
            image_workers = [w for w in workers if w == "image_analyst"]
            if not image_workers and "image_analyst" in BUILTIN_VIRTUAL_WORKERS:
                image_workers = ["image_analyst"]
            return TargetResolution(
                mode="virtual_team",
                primary_agent_id=primary.id,
                candidate_agent_ids=all_agent_ids,
                virtual_worker_names=image_workers,
                skip_pre_rag=False,
                reason="intent 'IMAGE_ANALYSIS' routed to virtual_team with image_analyst",
            )

        if intent == IntentType.COMPLEX:
            return TargetResolution(
                mode="virtual_team",
                primary_agent_id=primary.id,
                candidate_agent_ids=all_agent_ids,
                virtual_worker_names=workers,
                skip_pre_rag=False,
                reason="intent 'COMPLEX' requires supervisor coordination across virtual_team",
            )

        if intent == IntentType.ACTION:
            if len(active_agents) == 1:
                return TargetResolution(
                    mode="direct_agent",
                    primary_agent_id=primary.id,
                    candidate_agent_ids=[primary.id],
                    virtual_worker_names=[],
                    skip_pre_rag=False,
                    reason="intent 'ACTION' with single accessible agent runs directly",
                )
            return TargetResolution(
                mode="virtual_team",
                primary_agent_id=primary.id,
                candidate_agent_ids=all_agent_ids,
                virtual_worker_names=workers,
                skip_pre_rag=False,
                reason="intent 'ACTION' with multiple agents uses supervisor handoff",
            )

    #//- ưu tiên 3 (mặc định khi chưa có routing_decision): 1 agent đi thẳng, nhiều agent dùng virtual_team
    if len(active_agents) == 1:
        return TargetResolution(
            mode="direct_agent",
            primary_agent_id=primary.id,
            candidate_agent_ids=[primary.id],
            virtual_worker_names=[],
            skip_pre_rag=False,
            reason="single accessible agent defaults to direct_agent",
        )

    return TargetResolution(
        mode="virtual_team",
        primary_agent_id=primary.id,
        candidate_agent_ids=all_agent_ids,
        virtual_worker_names=workers,
        skip_pre_rag=False,
        reason="multiple accessible agents default to virtual_team supervisor",
    )
