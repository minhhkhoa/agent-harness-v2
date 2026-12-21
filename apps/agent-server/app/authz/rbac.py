#//- triển khai logic phân quyền rbac 3 tầng ưu tiên cho agent theo nguyên tắc default-deny
from app.core.context import ExecutionContext
from app.core.schemas import AgentMetadata, RolePolicy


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
