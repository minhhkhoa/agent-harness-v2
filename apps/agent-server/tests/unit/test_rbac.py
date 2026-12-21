#//- ma trận kiểm thử đầy đủ 3 tầng ưu tiên rbac và nguyên tắc default-deny
from app.authz.rbac import authorize_agent, filter_allowed_agents
from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, RolePolicy


def _make_agent(
    agent_id: str,
    access_level: str = "INTERNAL",
    allowed_roles: list[str] | None = None,
    is_active: bool = True,
) -> AgentMetadata:
    return AgentMetadata(
        id=agent_id,
        name=agent_id,
        access_level=access_level,  # type: ignore[arg-type]
        allowed_roles=allowed_roles or [],
        is_active=is_active,
    )


def test_tier3_allowed_agent_ids_overrides_lower_tiers() -> None:
    #//- tầng 3 cho phép agent admin nếu nằm trong allowed_agent_ids, và chặn agent public nếu không có
    public_agent = _make_agent("ag_public", access_level="PUBLIC")
    admin_agent = _make_agent("ag_admin", access_level="ADMIN")
    ctx = ExecutionContext(
        project_code="demo",
        role_code="guest",
        is_staff=False,
        allowed_agent_ids=["ag_admin"],
    )
    assert authorize_agent(ctx, admin_agent) is True
    assert authorize_agent(ctx, public_agent) is False

    #//- danh sách allowed_agent_ids rỗng phải chặn toàn bộ (default-deny)
    ctx_empty = ExecutionContext(project_code="demo", allowed_agent_ids=[])
    assert authorize_agent(ctx_empty, public_agent) is False


def test_tier2_allowed_roles_on_agent_and_role_agent_map() -> None:
    #//- kiểm tra allowed_roles trực tiếp trên agent (không phân biệt hoa/thường)
    policy = RolePolicy(
        admin_roles=["owner"],
        internal_roles=["staff"],
        role_agent_map={"cashier": ["ag_pos"]},
    )
    ag_restricted = _make_agent("ag_hr", access_level="PUBLIC", allowed_roles=["HR", "Owner"])
    ag_pos = _make_agent("ag_pos", access_level="ADMIN")
    ag_other = _make_agent("ag_other", access_level="INTERNAL")

    ctx_hr = ExecutionContext(project_code="demo", role_code="hr")
    ctx_guest = ExecutionContext(project_code="demo", role_code="guest")
    assert authorize_agent(ctx_hr, ag_restricted, policy) is True
    assert authorize_agent(ctx_guest, ag_restricted, policy) is False

    #//- role_agent_map chỉ mở đúng agent được ánh xạ cho role đó
    ctx_cashier = ExecutionContext(project_code="demo", role_code="cashier")
    assert authorize_agent(ctx_cashier, ag_pos, policy) is True
    assert authorize_agent(ctx_cashier, ag_other, policy) is False


def test_tier1_access_level_and_is_staff_fallback() -> None:
    #//- kiểm tra đủ PUBLIC < INTERNAL < ADMIN cùng fallback is_staff
    policy = RolePolicy(admin_roles=["owner"], internal_roles=["staff"])
    ag_pub = _make_agent("ag_pub", access_level="PUBLIC")
    ag_int = _make_agent("ag_int", access_level="INTERNAL")
    ag_adm = _make_agent("ag_adm", access_level="ADMIN")

    ctx_guest = ExecutionContext(project_code="demo", role_code="customer", is_staff=False)
    assert authorize_agent(ctx_guest, ag_pub, policy) is True
    assert authorize_agent(ctx_guest, ag_int, policy) is False
    assert authorize_agent(ctx_guest, ag_adm, policy) is False

    ctx_staff = ExecutionContext(project_code="demo", role_code="staff", is_staff=True)
    assert authorize_agent(ctx_staff, ag_int, policy) is True
    assert authorize_agent(ctx_staff, ag_adm, policy) is False

    #//- owner thuộc admin_roles nên truy cập được cả INTERNAL lẫn ADMIN
    ctx_owner = ExecutionContext(project_code="demo", role_code="owner", is_staff=True)
    assert authorize_agent(ctx_owner, ag_int, policy) is True
    assert authorize_agent(ctx_owner, ag_adm, policy) is True

    #//- fallback is_staff khi chưa có role_code cụ thể
    ctx_staff_no_role = ExecutionContext(project_code="demo", is_staff=True)
    assert authorize_agent(ctx_staff_no_role, ag_int, policy) is True
    assert authorize_agent(ctx_staff_no_role, ag_adm, policy) is False


def test_inactive_agent_and_filter_allowed_agents() -> None:
    #//- agent đã tắt luôn bị chặn kể cả với allowed_agent_ids
    inactive = _make_agent("ag_off", access_level="PUBLIC", is_active=False)
    active = _make_agent("ag_on", access_level="PUBLIC", is_active=True)
    ctx = ExecutionContext(project_code="demo", allowed_agent_ids=["ag_off", "ag_on"])

    assert authorize_agent(ctx, inactive) is False
    assert [a.id for a in filter_allowed_agents(ctx, [inactive, active])] == ["ag_on"]
