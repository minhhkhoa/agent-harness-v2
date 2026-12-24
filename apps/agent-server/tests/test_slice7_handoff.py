#//- bộ unit test cho validate_handoff, lưu phiên handoff redis cô lập tenant và compress_tool_output (slice 7.2)
from typing import Any

import pytest

from app.core.context import ExecutionContext
from app.core.errors import AppError
from app.core.schemas import AgentMetadata, RolePolicy
from app.runtime.graph_schemas import StructuredHandoff
from app.runtime.handoff import (
    clear_session_handoff,
    compress_tool_output,
    get_session_handoff,
    record_session_handoff,
    validate_handoff,
)
from app.tools.contract import ToolContract


class _FakeAsyncRedis:
    #//- redis giả lập trong bộ nhớ để test logic lưu/đọc/xóa và ttl không cần docker
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.data[key] = value
        self.ttls[key] = ex
        return True

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def delete(self, key: str) -> int:
        if key in self.data:
            del self.data[key]
            self.ttls.pop(key, None)
            return 1
        return 0


def _make_ctx(
    *,
    project_code: str = "demo",
    tenant_id: str = "default",
    session_id: str = "sess-1",
    role_code: str | None = "customer",
    is_staff: bool = False,
) -> ExecutionContext:
    #//- tạo ExecutionContext mẫu cho từng kịch bản rbac và cô lập tenant
    return ExecutionContext(
        project_code=project_code,
        tenant_id=tenant_id,
        session_id=session_id,
        role_code=role_code,
        is_staff=is_staff,
    )


def _make_agents() -> dict[str, AgentMetadata]:
    #//- tập agent mẫu phủ đủ public/internal/admin và tenant khác nhau
    return {
        "public_default": AgentMetadata(
            id="public_default",
            name="Public Default",
            access_level="PUBLIC",
            tenant_id="default",
        ),
        "admin_only": AgentMetadata(
            id="admin_only",
            name="Admin Only",
            access_level="ADMIN",
            tenant_id="default",
        ),
        "loc01_sales": AgentMetadata(
            id="loc01_sales",
            name="Loc 01 Sales",
            access_level="PUBLIC",
            tenant_id="loc_01",
        ),
        "loc02_sales": AgentMetadata(
            id="loc02_sales",
            name="Loc 02 Sales",
            access_level="PUBLIC",
            tenant_id="loc_02",
        ),
        "inactive_agent": AgentMetadata(
            id="inactive_agent",
            name="Inactive",
            access_level="PUBLIC",
            is_active=False,
        ),
    }


def _make_tools() -> dict[str, ToolContract]:
    #//- tập tool mẫu phủ quyền read và destructive để test rbac tầng handoff
    return {
        "read_order": ToolContract(
            name="read_order",
            description="đọc đơn hàng",
            access_level="read",
            source="http",
        ),
        "delete_order": ToolContract(
            name="delete_order",
            description="xóa đơn hàng",
            access_level="destructive",
            source="http",
            requires_hitl=True,
        ),
    }


def test_validate_handoff_allows_virtual_worker_and_public_agent() -> None:
    #//- cho phép handoff sang virtual worker built-in và agent public đúng tenant
    ctx = _make_ctx(tenant_id="loc_01", role_code="customer")
    agents = _make_agents()

    v_res = validate_handoff(ctx, "web_researcher", agents_by_id=agents)
    assert v_res.allowed is True
    assert v_res.target_is_virtual is True

    a_res = validate_handoff(ctx, "loc01_sales", agents_by_id=agents)
    assert a_res.allowed is True
    assert a_res.target_is_virtual is False


def test_validate_handoff_blocks_cross_tenant_and_default_leak() -> None:
    #//- chặn default nhìn thấy loc_01 và chặn loc_01 chuyển giao sang loc_02
    agents = _make_agents()

    default_ctx = _make_ctx(tenant_id="default")
    res_default = validate_handoff(default_ctx, "loc01_sales", agents_by_id=agents)
    assert res_default.allowed is False
    assert res_default.reason == "tenant_scope_denied"

    loc01_ctx = _make_ctx(tenant_id="loc_01")
    res_cross = validate_handoff(loc01_ctx, "loc02_sales", agents_by_id=agents)
    assert res_cross.allowed is False
    assert res_cross.reason == "tenant_scope_denied"


def test_validate_handoff_blocks_rbac_and_inactive_and_missing() -> None:
    #//- chặn handoff khi thiếu quyền agent, agent đang tắt hoặc không tồn tại
    agents = _make_agents()
    policy = RolePolicy(admin_roles=["admin"], internal_roles=["staff"])

    customer_ctx = _make_ctx(role_code="customer")
    assert validate_handoff(customer_ctx, "admin_only", agents_by_id=agents, role_policy=policy).reason == "agent_rbac_denied"
    assert validate_handoff(customer_ctx, "inactive_agent", agents_by_id=agents).reason == "target_agent_inactive"
    assert validate_handoff(customer_ctx, "ghost", agents_by_id=agents).reason == "target_agent_not_found"

    admin_ctx = _make_ctx(role_code="admin", is_staff=True)
    assert validate_handoff(admin_ctx, "admin_only", agents_by_id=agents, role_policy=policy).allowed is True


def test_validate_handoff_checks_selected_tools_rbac() -> None:
    #//- chặn handoff nếu selected_tools chứa tool vượt quyền hoặc không tồn tại
    agents = _make_agents()
    tools = _make_tools()
    policy = RolePolicy(
        admin_roles=["admin"],
        internal_roles=["staff"],
        role_tool_access={
            "customer": ["read"],
            "admin": ["read", "write", "destructive"],
        },
    )

    customer_ctx = _make_ctx(role_code="customer")
    denied = validate_handoff(
        customer_ctx,
        "public_default",
        agents_by_id=agents,
        role_policy=policy,
        selected_tools=["read_order", "delete_order", "unknown_tool"],
        tools_by_name=tools,
    )
    assert denied.allowed is False
    assert denied.reason == "tool_rbac_denied"
    assert denied.approved_tools == ["read_order"]
    assert "delete_order" in denied.denied_tools
    assert denied.denied_tools["unknown_tool"] == "tool_not_found"

    admin_ctx = _make_ctx(role_code="admin", is_staff=True)
    allowed = validate_handoff(
        admin_ctx,
        "public_default",
        agents_by_id=agents,
        role_policy=policy,
        selected_tools=["read_order", "delete_order"],
        tools_by_name=tools,
    )
    assert allowed.allowed is True
    assert allowed.approved_tools == ["read_order", "delete_order"]


async def test_session_handoff_record_get_clear_isolated_by_tenant() -> None:
    #//- đảm bảo record/get/clear cô lập tuyệt đối theo (project_code, tenant_id, session_id)
    fake_redis = _FakeAsyncRedis()
    ctx_loc1 = _make_ctx(project_code="proj_a", tenant_id="loc_01", session_id="s1")
    ctx_loc2 = _make_ctx(project_code="proj_a", tenant_id="loc_02", session_id="s1")
    ctx_other_proj = _make_ctx(project_code="proj_b", tenant_id="loc_01", session_id="s1")

    handoff = StructuredHandoff(
        from_agent="supervisor",
        to_agent="loc01_sales",
        task="kiểm tra đơn",
        result_summary="đã xong",
    )

    key = await record_session_handoff(fake_redis, ctx_loc1, handoff, ttl_seconds=600)  # type: ignore[arg-type]
    assert key == "agent_brain:proj_a:loc_01:handoff:s1"
    assert fake_redis.ttls[key] == 600

    loaded = await get_session_handoff(fake_redis, ctx_loc1)  # type: ignore[arg-type]
    assert loaded is not None
    assert loaded.handoff_id == handoff.handoff_id

    #//- tenant khác và project khác cùng session_id đều không đọc được
    assert await get_session_handoff(fake_redis, ctx_loc2) is None  # type: ignore[arg-type]
    assert await get_session_handoff(fake_redis, ctx_other_proj) is None  # type: ignore[arg-type]

    assert await clear_session_handoff(fake_redis, ctx_loc1) is True  # type: ignore[arg-type]
    assert await clear_session_handoff(fake_redis, ctx_loc1) is False  # type: ignore[arg-type]
    assert await get_session_handoff(fake_redis, ctx_loc1) is None  # type: ignore[arg-type]


async def test_session_handoff_rejects_invalid_key_segment() -> None:
    #//- chặn ký tự ':' hoặc khoảng trắng trong session_id để tránh redis key injection
    fake_redis = _FakeAsyncRedis()
    bad_ctx = _make_ctx(session_id="bad:session")
    with pytest.raises(AppError):
        await get_session_handoff(fake_redis, bad_ctx)  # type: ignore[arg-type]


def test_compress_tool_output_handles_short_json_and_long_text() -> None:
    #//- nén gọn dữ liệu dict/list và cắt chuỗi vượt ngưỡng kèm thông báo độ dài gốc
    assert compress_tool_output(None) == ""
    assert compress_tool_output("  ngắn gọn  ") == "ngắn gọn"

    payload: dict[str, Any] = {"ok": True, "items": [{"id": i, "text": "x" * 100} for i in range(50)]}
    compressed = compress_tool_output(payload, max_chars=250)
    assert len(compressed) <= 250
    assert "truncated, original_chars=" in compressed

    #//- đảm bảo không crash khi dict/list chứa kiểu dữ liệu không hỗ trợ json mặc định
    from datetime import datetime, timezone

    non_json_payload: dict[str, Any] = {"ts": datetime(2026, 1, 1, tzinfo=timezone.utc), "amount": 100}
    serialized = compress_tool_output(non_json_payload, max_chars=200)
    assert "2026-01-01" in serialized
