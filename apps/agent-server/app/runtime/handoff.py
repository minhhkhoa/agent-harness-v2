#//- quản lý chuyển giao có cấu trúc (handoff), kiểm tra rbac tầng handoff, lưu phiên redis và nén tool output (slice 7.2)
import json
import re
from dataclasses import dataclass, field
from typing import Any

from redis.asyncio import Redis

from app.authz.rbac import authorize_agent, authorize_tool_decision
from app.core.context import ExecutionContext
from app.core.enums import DEFAULT_TENANT_ID
from app.core.errors import AppError
from app.core.schemas import AgentMetadata, RolePolicy
from app.runtime.graph_schemas import BUILTIN_VIRTUAL_WORKERS, StructuredHandoff
from app.tools.contract import ToolContract

_INVALID_SEGMENT_RE = re.compile(r"[:\s]")
_DEFAULT_PREFIX = "agent_brain"
_DEFAULT_HANDOFF_TTL_SECONDS = 3600


@dataclass(frozen=True)
class HandoffValidationResult:
    #//- kết quả kiểm tra hợp lệ của 1 yêu cầu handoff kèm danh sách tool bị chặn và mã lý do
    allowed: bool
    reason: str
    target_is_virtual: bool = False
    approved_tools: list[str] = field(default_factory=list)
    denied_tools: dict[str, str] = field(default_factory=dict)


def _normalize_segment(value: str, field_name: str, allow_empty_default: str | None = None) -> str:
    #//- chuẩn hóa từng đoạn key redis để chặn injection dấu ':' hoặc khoảng trắng
    cleaned = (value or "").strip()
    if not cleaned:
        if allow_empty_default is not None:
            return allow_empty_default
        raise AppError(f"{field_name} must not be empty", status_code=400, code="bad_request")
    if _INVALID_SEGMENT_RE.search(cleaned):
        raise AppError(
            f"{field_name} must not contain ':' or whitespace",
            status_code=400,
            code="bad_request",
        )
    return cleaned


def _handoff_key(prefix: str, project_code: str, tenant_id: str, session_id: str) -> str:
    #//- tạo key redis cô lập tuyệt đối theo (project_code, tenant_id, session_id)
    project = _normalize_segment(project_code, "project_code")
    tenant = _normalize_segment(tenant_id, "tenant_id", allow_empty_default=DEFAULT_TENANT_ID)
    session = _normalize_segment(session_id, "session_id")
    return f"{prefix}:{project}:{tenant}:handoff:{session}"


def _is_tenant_visible(ctx_tenant_id: str, resource_tenant_id: str | None) -> bool:
    #//- kiểm tra phạm vi hiển thị tài nguyên theo đúng quy tắc cô lập multi-tenant
    current = (ctx_tenant_id or DEFAULT_TENANT_ID).strip() or DEFAULT_TENANT_ID
    owner = (resource_tenant_id or DEFAULT_TENANT_ID).strip() or DEFAULT_TENANT_ID
    if current == DEFAULT_TENANT_ID:
        return owner == DEFAULT_TENANT_ID
    return owner in {current, DEFAULT_TENANT_ID}


def validate_handoff(
    ctx: ExecutionContext,
    to_agent_id: str,
    *,
    agents_by_id: dict[str, AgentMetadata],
    role_policy: RolePolicy | None = None,
    selected_tools: list[str] | None = None,
    tools_by_name: dict[str, ToolContract] | None = None,
    allowed_virtual_workers: tuple[str, ...] = BUILTIN_VIRTUAL_WORKERS,
) -> HandoffValidationResult:
    #//- kiểm tra lại rbac 3 tầng, phạm vi tenant và quyền tool ngay thời điểm chuyển giao
    target_id = (to_agent_id or "").strip()
    if not target_id:
        return HandoffValidationResult(allowed=False, reason="empty_target_agent")

    is_virtual = target_id in allowed_virtual_workers
    if not is_virtual:
        target_agent = agents_by_id.get(target_id)
        if target_agent is None:
            return HandoffValidationResult(allowed=False, reason="target_agent_not_found")
        if not _is_tenant_visible(ctx.tenant_id, target_agent.tenant_id):
            return HandoffValidationResult(allowed=False, reason="tenant_scope_denied")
        if not target_agent.is_active:
            return HandoffValidationResult(allowed=False, reason="target_agent_inactive")
        if not authorize_agent(ctx, target_agent, role_policy):
            return HandoffValidationResult(allowed=False, reason="agent_rbac_denied")

    #//- nếu handoff có yêu cầu tool cụ thể thì kiểm tra từng tool theo rbac tầng tool
    approved: list[str] = []
    denied: dict[str, str] = {}
    if selected_tools:
        tool_map = tools_by_name or {}
        seen: set[str] = set()
        for raw_name in selected_tools:
            name = (raw_name or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            contract = tool_map.get(name)
            if contract is None:
                denied[name] = "tool_not_found"
                continue
            decision = authorize_tool_decision(ctx, contract, role_policy)
            if decision.allowed:
                approved.append(name)
            else:
                denied[name] = decision.reason

        if denied:
            return HandoffValidationResult(
                allowed=False,
                reason="tool_rbac_denied",
                target_is_virtual=is_virtual,
                approved_tools=approved,
                denied_tools=denied,
            )

    return HandoffValidationResult(
        allowed=True,
        reason="ok",
        target_is_virtual=is_virtual,
        approved_tools=approved,
        denied_tools={},
    )


async def record_session_handoff(
    redis_client: Redis,
    ctx: ExecutionContext,
    handoff: StructuredHandoff,
    *,
    key_prefix: str = _DEFAULT_PREFIX,
    ttl_seconds: int = _DEFAULT_HANDOFF_TTL_SECONDS,
) -> str:
    #//- lưu handoff gần nhất của phiên vào redis theo phạm vi (project_code, tenant_id, session_id)
    prefix = key_prefix.strip(":") or _DEFAULT_PREFIX
    key = _handoff_key(prefix, ctx.project_code, ctx.tenant_id, ctx.session_id)
    payload = handoff.model_dump_json()
    if ttl_seconds > 0:
        await redis_client.set(key, payload, ex=ttl_seconds)
    else:
        await redis_client.set(key, payload)
    return key


async def get_session_handoff(
    redis_client: Redis,
    ctx: ExecutionContext,
    *,
    key_prefix: str = _DEFAULT_PREFIX,
) -> StructuredHandoff | None:
    #//- đọc lại handoff gần nhất của phiên trong đúng phạm vi (project_code, tenant_id, session_id)
    prefix = key_prefix.strip(":") or _DEFAULT_PREFIX
    key = _handoff_key(prefix, ctx.project_code, ctx.tenant_id, ctx.session_id)
    raw = await redis_client.get(key)
    if not raw:
        return None
    text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
    return StructuredHandoff.model_validate_json(text)


async def clear_session_handoff(
    redis_client: Redis,
    ctx: ExecutionContext,
    *,
    key_prefix: str = _DEFAULT_PREFIX,
) -> bool:
    #//- xóa handoff đang lưu của phiên khi hoàn tất hoặc hủy luồng điều phối
    prefix = key_prefix.strip(":") or _DEFAULT_PREFIX
    key = _handoff_key(prefix, ctx.project_code, ctx.tenant_id, ctx.session_id)
    deleted = await redis_client.delete(key)
    return bool(deleted)


def compress_tool_output(
    raw_output: Any,
    max_chars: int = 2000,
) -> str:
    #//- chuẩn hóa và cắt gọn dữ liệu thô từ tool để tránh phình token khi trả về supervisor
    if raw_output is None:
        return ""
    if isinstance(raw_output, str):
        text = raw_output.strip()
    elif isinstance(raw_output, (dict, list)):
        text = json.dumps(raw_output, ensure_ascii=False, separators=(",", ":"), default=str)
    else:
        text = str(raw_output).strip()

    limit = max(64, int(max_chars))
    if len(text) <= limit:
        return text

    suffix = f"... [truncated, original_chars={len(text)}]"
    keep = max(0, limit - len(suffix))
    return f"{text[:keep]}{suffix}"
