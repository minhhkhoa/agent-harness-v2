#//- bộ unit test cho contract multi-agent graph và hàm resolve_target (slice 7.1)
import pytest
from pydantic import ValidationError

from app.core.errors import NotFoundError
from app.core.schemas import AgentMetadata
from app.routing.schemas import RoutingDecision
from app.runtime.graph_schemas import (
    BUILTIN_VIRTUAL_WORKERS,
    AgentGraphState,
    PendingApproval,
    ResumeRequest,
    StructuredHandoff,
)
from app.runtime.target_resolver import resolve_target


def _make_agent(agent_id: str, is_active: bool = True) -> AgentMetadata:
    #//- tạo metadata agent mẫu phục vụ kiểm thử phân giải đích
    return AgentMetadata(
        id=agent_id,
        name=f"Agent {agent_id}",
        description=f"Mô tả cho {agent_id}",
        is_active=is_active,
    )


def _make_routing(intent: str) -> RoutingDecision:
    #//- tạo kết quả intent router mẫu theo loại intent cần test
    return RoutingDecision(intent=intent, confidence=0.9, matched_layer="regex")  # type: ignore[arg-type]


def test_structured_handoff_defaults_and_validation() -> None:
    #//- kiểm tra schema handoff json sinh id/timestamp mặc định và chặn trường rỗng
    handoff = StructuredHandoff(
        from_agent="supervisor",
        to_agent="web_researcher",
        task="tìm thông tin mới",
        result_summary="đã tìm xong",
        selected_tools=["search_web"],
    )
    assert handoff.handoff_id
    assert handoff.created_at
    assert handoff.status == "success"
    assert handoff.error is None

    with pytest.raises(ValidationError):
        StructuredHandoff(from_agent="", to_agent="worker", task="abc")


def test_pending_approval_and_resume_request_validation() -> None:
    #//- kiểm tra schema hitl pending_approval và payload resume
    pending = PendingApproval(
        project_code="demo",
        tenant_id="loc_01",
        session_id="sess-1",
        trace_id="trace-1",
        agent_id="order_agent",
        tool_name="delete_order",
        tool_arguments={"order_id": "123"},
        reason="destructive tool requires human approval",
    )
    assert pending.status == "pending_approval"
    assert pending.approval_id

    resume = ResumeRequest(
        approval_id=pending.approval_id,
        project_code="demo",
        tenant_id="loc_01",
        session_id="sess-1",
        decision="approve",
        decided_by="admin_01",
    )
    assert resume.decision == "approve"

    with pytest.raises(ValidationError):
        ResumeRequest(
            approval_id="id",
            project_code="demo",
            session_id="sess-1",
            decision="maybe",  # type: ignore[arg-type]
        )


def test_agent_graph_state_accepts_partial_fields() -> None:
    #//- đảm bảo typeddict state dùng được theo dạng cập nhật từng phần trong langgraph
    state: AgentGraphState = {
        "user_message": "xin chào",
        "handoffs": [],
        "should_stop": False,
        "turn_step_count": 0,
        "max_steps": 4,
    }
    assert state["user_message"] == "xin chào"
    assert state["max_steps"] == 4


def test_resolve_target_explicit_agent_id_goes_direct() -> None:
    #//- khi client truyền thẳng agent_id hợp lệ thì bỏ qua supervisor để đi direct_agent
    agents = [_make_agent("sales"), _make_agent("booking")]
    res = resolve_target(
        accessible_agents=agents,
        requested_agent_id="booking",
        routing_decision=_make_routing("COMPLEX"),
    )
    assert res.mode == "direct_agent"
    assert res.primary_agent_id == "booking"
    assert res.candidate_agent_ids == ["booking"]
    assert res.virtual_worker_names == []


def test_resolve_target_raises_when_missing_or_inactive() -> None:
    #//- chặn khi không có agent khả dụng hoặc agent_id yêu cầu không tồn tại/đang tắt
    with pytest.raises(NotFoundError):
        resolve_target(accessible_agents=[])

    with pytest.raises(NotFoundError):
        resolve_target(accessible_agents=[_make_agent("a", is_active=False)])

    with pytest.raises(NotFoundError):
        resolve_target(
            accessible_agents=[_make_agent("a"), _make_agent("b", is_active=False)],
            requested_agent_id="b",
        )


@pytest.mark.parametrize(
    ("intent", "expected_skip_pre_rag"),
    [
        ("CHITCHAT", True),
        ("MATH", True),
        ("DATE", True),
        ("KNOWLEDGE", False),
    ],
)
def test_resolve_target_direct_intents(intent: str, expected_skip_pre_rag: bool) -> None:
    #//- các intent đơn giản đi thẳng direct_agent; riêng knowledge giữ lại pre-rag
    agents = [_make_agent("general"), _make_agent("order")]
    res = resolve_target(
        accessible_agents=agents,
        routing_decision=_make_routing(intent),
        default_agent_id="order",
    )
    assert res.mode == "direct_agent"
    assert res.primary_agent_id == "order"
    assert res.skip_pre_rag is expected_skip_pre_rag


def test_resolve_target_image_analysis_uses_image_analyst() -> None:
    #//- intent đọc ảnh đi virtual_team có image_analyst và giữ pre-rag để đối chiếu nghiệp vụ khi cần
    res = resolve_target(
        accessible_agents=[_make_agent("general")],
        routing_decision=_make_routing("IMAGE_ANALYSIS"),
    )
    assert res.mode == "virtual_team"
    assert res.virtual_worker_names == ["image_analyst"]
    assert res.skip_pre_rag is False


def test_resolve_target_complex_uses_full_virtual_team() -> None:
    #//- intent complex điều phối đầy đủ các agent và 3 virtual worker mặc định
    agents = [_make_agent("sales"), _make_agent("support")]
    res = resolve_target(
        accessible_agents=agents,
        routing_decision=_make_routing("COMPLEX"),
    )
    assert res.mode == "virtual_team"
    assert res.candidate_agent_ids == ["sales", "support"]
    assert res.virtual_worker_names == list(BUILTIN_VIRTUAL_WORKERS)
    assert res.skip_pre_rag is False


def test_resolve_target_action_depends_on_agent_count() -> None:
    #//- action với 1 agent đi thẳng; nhiều agent đi virtual_team; đều giữ pre-rag phòng khi cần chính sách
    single = resolve_target(
        accessible_agents=[_make_agent("booking")],
        routing_decision=_make_routing("ACTION"),
    )
    assert single.mode == "direct_agent"
    assert single.skip_pre_rag is False

    multi = resolve_target(
        accessible_agents=[_make_agent("booking"), _make_agent("billing")],
        routing_decision=_make_routing("ACTION"),
    )
    assert multi.mode == "virtual_team"
    assert multi.skip_pre_rag is False


def test_resolve_target_without_routing_decision() -> None:
    #//- mặc định khi không có kết quả intent router: 1 agent đi direct, nhiều agent đi virtual_team
    single = resolve_target(accessible_agents=[_make_agent("only_one")])
    assert single.mode == "direct_agent"

    multi = resolve_target(accessible_agents=[_make_agent("a"), _make_agent("b")])
    assert multi.mode == "virtual_team"


def test_resolve_target_filters_unknown_virtual_workers() -> None:
    #//- loại bỏ tên worker lạ không nằm trong danh sách built-in hợp lệ
    res = resolve_target(
        accessible_agents=[_make_agent("a"), _make_agent("b")],
        routing_decision=_make_routing("COMPLEX"),
        virtual_worker_names=["analyst", "unknown_worker", "  ", "analyst"],
    )
    assert res.virtual_worker_names == ["analyst"]
