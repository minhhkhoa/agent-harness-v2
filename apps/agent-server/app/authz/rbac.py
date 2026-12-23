#//- triển khai logic phân quyền rbac 3 tầng cho agent và rbac tầng tool theo nguyên tắc default-deny
from dataclasses import dataclass

from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, RolePolicy
from app.tools.contract import ToolContract


@dataclass(frozen=True)
class ToolAuthzDecision:
    #//- kết quả kiểm tra quyền cho 1 tool kèm mã lý do khi bị từ chối để dễ debug
    allowed: bool
    reason: str


def _normalize_roles(roles: list[str] | None) -> set[str]:
    #//- chuẩn hóa danh sách role về chữ thường, loại bỏ khoảng trắng và phần tử rỗng
    if not roles:
        return set()
    return {role.strip().lower() for role in roles if role and role.strip()}


def authorize_agent(
    ctx: ExecutionContext,
    agent: AgentMetadata,
    role_policy: RolePolicy | None = None,
) -> bool:
    #//- kiểm tra quyền truy cập 1 agent theo đúng thứ tự ưu tiên 3 tầng (default-deny)
    if not agent.is_active:
        return False

    role_code = (ctx.role_code or "").strip().lower()

    #//- tầng 3 (cao nhất): danh sách allowed_agent_ids truyền tường minh trong runtime request
    if ctx.allowed_agent_ids is not None:
        allowed_ids = {aid.strip() for aid in ctx.allowed_agent_ids if aid and aid.strip()}
        return agent.id in allowed_ids

    #//- tầng 2: allowed_roles gắn trực tiếp trên metadata agent hoặc role_agent_map trong role_policy
    agent_allowed_roles = _normalize_roles(agent.allowed_roles)
    if agent_allowed_roles:
        return bool(role_code and role_code in agent_allowed_roles)

    if role_policy is not None and role_code:
        for policy_role, mapped_agent_ids in role_policy.role_agent_map.items():
            if policy_role.strip().lower() == role_code:
                return agent.id in {aid.strip() for aid in mapped_agent_ids if aid and aid.strip()}

    #//- tầng 1: access_level đối chiếu admin_roles / internal_roles (fallback is_staff)
    level = agent.access_level
    if level == "PUBLIC":
        return True

    admin_roles = _normalize_roles(role_policy.admin_roles if role_policy else None)
    internal_roles = _normalize_roles(role_policy.internal_roles if role_policy else None)

    if level == "ADMIN":
        if role_code and role_code in admin_roles:
            return True
        return False

    if level == "INTERNAL":
        if role_code and (role_code in internal_roles or role_code in admin_roles):
            return True
        #//- fallback is_staff chỉ áp dụng khi không có role_code hoặc role_policy không khai báo danh sách rõ
        if ctx.is_staff and (not internal_roles or not role_code):
            return True
        return False

    return False


def filter_allowed_agents(
    ctx: ExecutionContext,
    agents: list[AgentMetadata],
    role_policy: RolePolicy | None = None,
) -> list[AgentMetadata]:
    #//- lọc danh sách agent được phép truy cập theo rbac 3 tầng
    return [agent for agent in agents if authorize_agent(ctx, agent, role_policy)]


def authorize_tool_decision(
    ctx: ExecutionContext,
    tool: ToolContract,
    role_policy: RolePolicy | None = None,
) -> ToolAuthzDecision:
    #//- kiểm tra quyền sử dụng 1 tool (default-deny) và trả kèm mã lý do để tránh mất tool im lặng
    if not tool.is_active:
        return ToolAuthzDecision(allowed=False, reason="tool_inactive")

    role_code = (ctx.role_code or "").strip().lower()

    #//- tầng ưu tiên riêng của tool: nếu khai báo allowed_roles thì bắt buộc role_code phải khớp
    tool_allowed_roles = _normalize_roles(tool.allowed_roles)
    if tool_allowed_roles:
        if not role_code:
            return ToolAuthzDecision(allowed=False, reason="missing_role_code_for_allowed_roles")
        if role_code in tool_allowed_roles:
            return ToolAuthzDecision(allowed=True, reason="matched_tool_allowed_roles")
        return ToolAuthzDecision(allowed=False, reason="role_not_in_tool_allowed_roles")

    #//- tầng role_tool_access: dự án tự ánh xạ role tùy biến -> danh sách mức quyền (read/write/destructive)
    level = tool.access_level
    if role_policy is not None and role_code and role_policy.role_tool_access:
        for policy_role, allowed_levels in role_policy.role_tool_access.items():
            if policy_role.strip().lower() == role_code:
                if level in allowed_levels:
                    return ToolAuthzDecision(allowed=True, reason="matched_role_tool_access")
                return ToolAuthzDecision(allowed=False, reason="role_tool_access_denied")

    #//- tầng fallback theo access_level (không tự nới quyền khi đi qua tầng 3 agent)
    if level == "read":
        return ToolAuthzDecision(allowed=True, reason="read_level_allowed")

    admin_roles = _normalize_roles(role_policy.admin_roles if role_policy else None)
    internal_roles = _normalize_roles(role_policy.internal_roles if role_policy else None)

    if level == "write":
        if role_code and (role_code in internal_roles or role_code in admin_roles):
            return ToolAuthzDecision(allowed=True, reason="write_role_allowed")
        #//- chỉ fallback is_staff khi dự án chưa cấu hình internal_roles (tránh bypass khi rơi role_code)
        if ctx.is_staff and not internal_roles:
            return ToolAuthzDecision(allowed=True, reason="write_staff_fallback_allowed")
        return ToolAuthzDecision(allowed=False, reason="write_requires_internal_or_admin")

    if level == "destructive":
        #//- tuyệt đối không fallback is_staff cho tool destructive để tránh nhân viên thường chạy lệnh xóa
        if role_code and role_code in admin_roles:
            return ToolAuthzDecision(allowed=True, reason="destructive_admin_allowed")
        return ToolAuthzDecision(allowed=False, reason="destructive_requires_admin")

    return ToolAuthzDecision(allowed=False, reason="unknown_access_level")


def authorize_tool(
    ctx: ExecutionContext,
    tool: ToolContract,
    role_policy: RolePolicy | None = None,
) -> bool:
    #//- hàm rút gọn trả về bool khi chỉ cần kiểm tra nhanh quyền tool
    return authorize_tool_decision(ctx, tool, role_policy).allowed


def filter_allowed_tools_with_reasons(
    ctx: ExecutionContext,
    tools: list[ToolContract],
    role_policy: RolePolicy | None = None,
) -> tuple[list[ToolContract], dict[str, str]]:
    #//- lọc danh sách tool hợp lệ và thu thập bản đồ {tool_name: deny_reason} cho các tool bị chặn
    allowed: list[ToolContract] = []
    denied_reasons: dict[str, str] = {}
    for tool in tools:
        decision = authorize_tool_decision(ctx, tool, role_policy)
        if decision.allowed:
            allowed.append(tool)
        else:
            denied_reasons[tool.name] = decision.reason
    return allowed, denied_reasons


def filter_allowed_tools(
    ctx: ExecutionContext,
    tools: list[ToolContract],
    role_policy: RolePolicy | None = None,
) -> list[ToolContract]:
    #//- lọc danh sách tool được phép truy cập theo rbac tầng tool
    allowed, _ = filter_allowed_tools_with_reasons(ctx, tools, role_policy)
    return allowed
