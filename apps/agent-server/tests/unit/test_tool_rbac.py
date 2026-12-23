#//- kiểm thử unit ma trận phân quyền rbac tầng tool (slice 5.1) và routing schemas
import pytest
from pydantic import ValidationError

from app.authz.rbac import (
    authorize_tool,
    authorize_tool_decision,
    filter_allowed_tools,
    filter_allowed_tools_with_reasons,
)
from app.core.context import ExecutionContext
from app.core.schemas import RolePolicy, ToolMetadata
from app.routing.schemas import (
    DialogueContext,
    LocaleRules,
    RoutingDecision,
    ToolFilterResult,
    ToolScore,
)
from app.tools.contract import ToolContract


def _make_ctx(
    *,
    role_code: str | None = None,
    is_staff: bool = False,
    allowed_agent_ids: list[str] | None = None,
) -> ExecutionContext:
    #//- tạo ExecutionContext mẫu cho test rbac tầng tool
    return ExecutionContext(
        project_code="demo",
        tenant_id="default",
        role_code=role_code,
        is_staff=is_staff,
        allowed_agent_ids=allowed_agent_ids,
    )


def _make_policy() -> RolePolicy:
    #//- tạo role_policy chuẩn gồm admin_roles và internal_roles
    return RolePolicy(
        admin_roles=["admin", "owner"],
        internal_roles=["staff", "receptionist"],
        role_agent_map={"manager": ["ops_agent"]},
    )


def _make_tool(
    name: str,
    access_level: str = "read",
    *,
    allowed_roles: list[str] | None = None,
    is_active: bool = True,
) -> ToolContract:
    #//- tạo ToolContract qua from_metadata để kiểm thử đồng thời mapping từ ToolMetadata
    meta = ToolMetadata(
        id=f"id_{name}",
        name=name,
        access_level=access_level,  # type: ignore[arg-type]
        allowed_roles=allowed_roles or [],
        is_active=is_active,
    )
    return ToolContract.from_metadata(meta, project_code="demo")


def test_inactive_tool_is_always_denied() -> None:
    #//- tool không hoạt động luôn bị từ chối kể cả với admin
    tool = _make_tool("disabled_tool", "read", is_active=False)
    decision = authorize_tool_decision(_make_ctx(role_code="admin"), tool, _make_policy())
    assert decision.allowed is False
    assert decision.reason == "tool_inactive"


def test_access_level_matrix_for_public_internal_admin() -> None:
    #//- kiểm tra ma trận read / write / destructive cho 3 nhóm vai trò cơ bản
    policy = _make_policy()
    t_read = _make_tool("list_items", "read")
    t_write = _make_tool("create_item", "write")
    t_dest = _make_tool("delete_item", "destructive")

    guest = _make_ctx(role_code="guest", is_staff=False)
    assert authorize_tool(guest, t_read, policy) is True
    assert authorize_tool(guest, t_write, policy) is False
    assert authorize_tool_decision(guest, t_write, policy).reason == "write_requires_internal_or_admin"
    assert authorize_tool(guest, t_dest, policy) is False
    assert authorize_tool_decision(guest, t_dest, policy).reason == "destructive_requires_admin"

    staff = _make_ctx(role_code="staff", is_staff=True)
    assert authorize_tool(staff, t_read, policy) is True
    assert authorize_tool(staff, t_write, policy) is True
    assert authorize_tool(staff, t_dest, policy) is False
    assert authorize_tool_decision(staff, t_dest, policy).reason == "destructive_requires_admin"

    admin = _make_ctx(role_code="admin", is_staff=True)
    assert authorize_tool(admin, t_read, policy) is True
    assert authorize_tool(admin, t_write, policy) is True
    assert authorize_tool(admin, t_dest, policy) is True


def test_staff_fallback_never_unlocks_destructive() -> None:
    #//- cờ is_staff chỉ fallback cho write khi thiếu role/internal_roles, không bao giờ mở destructive
    empty_policy = RolePolicy(admin_roles=[], internal_roles=[])
    staff_no_role = _make_ctx(role_code=None, is_staff=True)

    assert authorize_tool(staff_no_role, _make_tool("read_t", "read"), empty_policy) is True
    assert authorize_tool(staff_no_role, _make_tool("write_t", "write"), empty_policy) is True
    assert authorize_tool(staff_no_role, _make_tool("dest_t", "destructive"), empty_policy) is False


def test_staff_fallback_denied_when_internal_roles_configured_and_role_missing() -> None:
    #//- khi dự án đã cấu hình internal_roles mà caller làm rơi role_code thì phải chặn write (default-deny)
    configured_policy = _make_policy()
    staff_no_role = _make_ctx(role_code=None, is_staff=True)

    assert authorize_tool(staff_no_role, _make_tool("read_t", "read"), configured_policy) is True
    assert authorize_tool(staff_no_role, _make_tool("write_t", "write"), configured_policy) is False
    assert (
        authorize_tool_decision(staff_no_role, _make_tool("write_t", "write"), configured_policy).reason
        == "write_requires_internal_or_admin"
    )
    assert authorize_tool(staff_no_role, _make_tool("dest_t", "destructive"), configured_policy) is False


def test_role_tool_access_custom_roles_and_empty_lock() -> None:
    #//- kiểm tra role_tool_access cho role tùy biến (không phân biệt hoa thường) và khóa cả read bằng []
    policy = RolePolicy(
        admin_roles=["admin"],
        internal_roles=["staff"],
        role_tool_access={
            "Cashier": ["read", "write"],
            "branch_manager": ["read", "write", "destructive"],
            "blocked_guest": [],
        },
    )
    t_read = _make_tool("get_item", "read")
    t_write = _make_tool("create_order", "write")
    t_dest = _make_tool("delete_order", "destructive")
    t_special = _make_tool("refund_order", "write", allowed_roles=["accountant"])

    cashier = _make_ctx(role_code="cashier", is_staff=False)
    assert authorize_tool(cashier, t_read, policy) is True
    assert authorize_tool(cashier, t_write, policy) is True
    assert authorize_tool_decision(cashier, t_write, policy).reason == "matched_role_tool_access"
    assert authorize_tool(cashier, t_dest, policy) is False
    assert authorize_tool_decision(cashier, t_dest, policy).reason == "role_tool_access_denied"
    #//- tool có allowed_roles riêng luôn ưu tiên cao hơn role_tool_access
    assert authorize_tool(cashier, t_special, policy) is False
    assert authorize_tool_decision(cashier, t_special, policy).reason == "role_not_in_tool_allowed_roles"

    manager = _make_ctx(role_code="branch_manager", is_staff=False)
    assert authorize_tool(manager, t_dest, policy) is True

    blocked = _make_ctx(role_code="blocked_guest", is_staff=False)
    assert authorize_tool(blocked, t_read, policy) is False
    assert authorize_tool_decision(blocked, t_read, policy).reason == "role_tool_access_denied"


def test_tier3_allowed_agent_ids_does_not_escalate_tool_rights() -> None:
    #//- user qua agent tầng 3 mà thiếu role_code/is_staff vẫn bị chặn write/destructive (default-deny)
    policy = _make_policy()
    ctx = _make_ctx(role_code=None, is_staff=False, allowed_agent_ids=["ops_agent"])

    assert authorize_tool(ctx, _make_tool("read_t", "read"), policy) is True
    assert authorize_tool(ctx, _make_tool("write_t", "write"), policy) is False
    assert authorize_tool(ctx, _make_tool("dest_t", "destructive"), policy) is False


def test_tool_allowed_roles_overrides_access_level_and_rescues_tier2_role() -> None:
    #//- role manager qua tầng 2 chưa nằm trong internal_roles/admin_roles vẫn dùng được tool gắn allowed_roles riêng
    policy = _make_policy()
    refund = _make_tool("refund_order", "write", allowed_roles=["Manager", "accountant"])

    manager = _make_ctx(role_code="manager", is_staff=False)
    staff = _make_ctx(role_code="staff", is_staff=True)
    missing_role = _make_ctx(role_code=None, is_staff=True)

    assert authorize_tool(manager, refund, policy) is True
    assert authorize_tool_decision(manager, refund, policy).reason == "matched_tool_allowed_roles"
    assert authorize_tool(staff, refund, policy) is False
    assert authorize_tool_decision(staff, refund, policy).reason == "role_not_in_tool_allowed_roles"
    assert authorize_tool(missing_role, refund, policy) is False
    assert authorize_tool_decision(missing_role, refund, policy).reason == "missing_role_code_for_allowed_roles"


def test_filter_allowed_tools_collects_deny_reasons() -> None:
    #//- kiểm tra filter_allowed_tools_with_reasons trả đúng tool được phép và bản đồ lý do từ chối
    policy = _make_policy()
    tools = [
        _make_tool("t_read", "read"),
        _make_tool("t_write", "write"),
        _make_tool("t_dest", "destructive"),
        _make_tool("t_off", "read", is_active=False),
    ]
    ctx = _make_ctx(role_code="customer", is_staff=False)
    allowed, denied = filter_allowed_tools_with_reasons(ctx, tools, policy)

    assert [t.name for t in allowed] == ["t_read"]
    assert denied == {
        "t_write": "write_requires_internal_or_admin",
        "t_dest": "destructive_requires_admin",
        "t_off": "tool_inactive",
    }
    assert [t.name for t in filter_allowed_tools(ctx, tools, policy)] == ["t_read"]


def test_routing_schemas_validation() -> None:
    #//- đảm bảo các pydantic contract cho routing validate đúng kiểu và giới hạn giá trị
    decision = RoutingDecision(
        intent="ACTION",
        confidence=0.85,
        routing_role="INTERNAL",
        matched_layer="bm25",
        active_clauses=["tạo lịch hẹn"],
        detected_entities=["2026-12-24"],
        tool_scores=[ToolScore(tool_name="create_booking", tool_id="tb1", score=1.8, matched_terms=["lịch"])],
        latency_ms=2.3,
        reason="matched_bm25",
    )
    assert decision.intent == "ACTION"
    assert decision.routing_role == "INTERNAL"
    assert RoutingDecision(intent="CHITCHAT").routing_role == "PUBLIC"
    assert LocaleRules(locale="en", strip_accents=False).locale == "en"
    assert DialogueContext(has_pending_confirmation=True).has_pending_confirmation is True
    assert ToolFilterResult(selected_tools=["create_booking"], allowed_tools=["create_booking"]).selected_tools == [
        "create_booking"
    ]

    with pytest.raises(ValidationError):
        RoutingDecision(intent="ACTION", confidence=1.5)

    with pytest.raises(ValidationError):
        RoutingDecision(intent="ACTION", routing_role="customer")  # type: ignore[arg-type]
