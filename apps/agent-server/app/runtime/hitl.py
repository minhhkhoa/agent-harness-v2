#//- quản lý chốt chặn hitl (human-in-the-loop): lưu pending_approval cô lập trên redis và xử lý approve/reject (slice 7.5)
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from redis.asyncio import Redis

from app.core.context import ExecutionContext
from app.core.enums import DEFAULT_TENANT_ID, ToolAccessLevel
from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.runtime.graph_schemas import (
    PendingApproval,
    ResumeRequest,
    ResumeResponse,
)
from app.runtime.handoff import _normalize_segment, compress_tool_output
from app.tools.contract import ToolContract, ToolResult

_DEFAULT_PREFIX = "agent_brain"
_DEFAULT_APPROVAL_TTL_SECONDS = 1800

#//- lua script compare-and-swap bảo đảm chỉ 1 request duy nhất chốt được quyết định hitl (chống race condition)
_CLAIM_APPROVAL_LUA = (
    "local current = redis.call('get', KEYS[1]) "
    "if not current then return 0 end "
    "if current ~= ARGV[1] then return -1 end "
    "if tonumber(ARGV[3]) > 0 then "
    "  redis.call('set', KEYS[1], ARGV[2], 'EX', ARGV[3]) "
    "else "
    "  redis.call('set', KEYS[1], ARGV[2]) "
    "end "
    "return 1"
)

ToolRunnerFn = Callable[
    [str, dict[str, Any], ExecutionContext],
    Awaitable[ToolResult],
]


def _utc_now_iso() -> str:
    #//- trả về mốc thời gian utc chuẩn iso-8601
    return datetime.now(timezone.utc).isoformat()


def format_pending_approval_message(pending: PendingApproval | None) -> str:
    #//- tạo thông báo xác nhận hitl rõ ràng, không lộ tên agent nội bộ hay mã approval_id thô trong lời thoại
    if pending is None:
        return "Thao tác này cần bạn xác nhận trước khi thực hiện. Vui lòng bấm **Phê duyệt** để tiếp tục hoặc **Từ chối** để hủy."
    lines = ["Thao tác này cần bạn xác nhận trước khi thực hiện:", f"- **Hành động:** `{pending.tool_name}`"]
    for key, value in (pending.tool_arguments or {}).items():
        lines.append(f"- **{key}:** `{value}`")
    lines.append("")
    lines.append("Vui lòng bấm **Phê duyệt** để thực hiện hoặc **Từ chối** để hủy.")
    return "\n".join(lines)


def _approval_key(prefix: str, project_code: str, tenant_id: str, approval_id: str) -> str:
    #//- tạo key redis cô lập theo (project_code, tenant_id, approval_id) chống injection dấu ':'
    project = _normalize_segment(project_code, "project_code")
    tenant = _normalize_segment(tenant_id, "tenant_id", allow_empty_default=DEFAULT_TENANT_ID)
    aid = _normalize_segment(approval_id, "approval_id")
    return f"{prefix}:{project}:{tenant}:hitl:{aid}"


def requires_hitl_approval(contract: ToolContract | None) -> bool:
    #//- nguồn chân lý duy nhất kiểm tra tool có bắt buộc chờ duyệt hitl hay không
    if contract is None:
        return False
    return bool(contract.requires_hitl or contract.access_level == ToolAccessLevel.DESTRUCTIVE)


def build_pending_approval(
    *,
    ctx: ExecutionContext,
    trace_id: str,
    agent_id: str,
    tool_name: str,
    tool_arguments: dict[str, Any],
    reason: str = "",
) -> PendingApproval:
    #//- tạo bản ghi pending_approval đầy đủ ngữ cảnh để lưu redis và hiển thị cho người duyệt
    return PendingApproval(
        project_code=ctx.project_code,
        tenant_id=ctx.tenant_id,
        session_id=ctx.session_id,
        trace_id=trace_id or ctx.session_id,
        user_id=ctx.user_id,
        staff_id=ctx.staff_id,
        agent_id=agent_id,
        tool_name=tool_name,
        tool_arguments=dict(tool_arguments),
        reason=reason or f"tool '{tool_name}' requires human approval",
    )


class RedisApprovalStore:
    #//- lưu trữ và kiểm soát trạng thái duyệt hitl cô lập theo project/tenant trên redis
    def __init__(
        self,
        redis_client: Redis,
        *,
        key_prefix: str = _DEFAULT_PREFIX,
        ttl_seconds: int = _DEFAULT_APPROVAL_TTL_SECONDS,
    ) -> None:
        self._redis = redis_client
        self._prefix = key_prefix.strip(":") or _DEFAULT_PREFIX
        self._ttl_seconds = max(0, int(ttl_seconds))

    async def save(self, approval: PendingApproval) -> str:
        #//- lưu bản ghi approval vào redis kèm ttl cấu hình được
        key = _approval_key(
            self._prefix,
            approval.project_code,
            approval.tenant_id,
            approval.approval_id,
        )
        payload = approval.model_dump_json()
        if self._ttl_seconds > 0:
            await self._redis.set(key, payload, ex=self._ttl_seconds)
        else:
            await self._redis.set(key, payload)
        return key

    async def get(
        self,
        project_code: str,
        tenant_id: str,
        approval_id: str,
    ) -> PendingApproval | None:
        #//- đọc bản ghi approval đúng phạm vi (project_code, tenant_id); không rò chéo tenant
        key = _approval_key(self._prefix, project_code, tenant_id, approval_id)
        raw = await self._redis.get(key)
        if not raw:
            return None
        text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
        return PendingApproval.model_validate_json(text)

    async def claim_decision(self, req: ResumeRequest) -> PendingApproval:
        #//- xác thực phạm vi, chặn duyệt lại (409) và chốt trạng thái trước khi thực thi tool destructive
        key = _approval_key(self._prefix, req.project_code, req.tenant_id, req.approval_id)
        raw = await self._redis.get(key)
        if not raw:
            raise NotFoundError(
                f"approval '{req.approval_id}' not found in scope '{req.project_code}/{req.tenant_id}'"
            )

        text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
        approval = PendingApproval.model_validate_json(text)

        if approval.session_id != req.session_id:
            raise ForbiddenError("approval does not belong to current session_id")

        if approval.status != "pending_approval":
            raise ConflictError(
                f"approval '{req.approval_id}' has already been decided ({approval.status})"
            )

        new_status = "approved" if req.decision == "approve" else "rejected"
        updated = approval.model_copy(
            update={
                "status": new_status,
                "decided_at": _utc_now_iso(),
                "decided_by": req.decided_by,
            }
        )
        updated_payload = updated.model_dump_json()
        #//- cập nhật nguyên tử bằng lua cas để chặn 2 request duyệt song song cùng chạy tool destructive
        claimed = await self._redis.eval(
            _CLAIM_APPROVAL_LUA,
            1,
            key,
            text,
            updated_payload,
            self._ttl_seconds,
        )
        if claimed == 0:
            raise NotFoundError(
                f"approval '{req.approval_id}' not found in scope '{req.project_code}/{req.tenant_id}'"
            )
        if claimed != 1:
            raise ConflictError(
                f"approval '{req.approval_id}' has already been decided concurrently"
            )
        return updated


def make_hitl_tool_runner(
    base_runner: ToolRunnerFn,
    *,
    tools_by_name: dict[str, ToolContract] | None,
    approval_store: RedisApprovalStore | None = None,
    trace_id: str = "",
    agent_id: str = "supervisor",
    captured_approvals: list[PendingApproval] | None = None,
) -> ToolRunnerFn:
    #//- bọc tool_runner tại đúng thời điểm đã có đủ tool_name và tool_arguments để tạm dừng hitl
    contracts = tools_by_name or {}

    async def _wrapped(
        tool_name: str,
        args: dict[str, Any],
        ctx: ExecutionContext,
    ) -> ToolResult:
        contract = contracts.get(tool_name)
        if requires_hitl_approval(contract):
            access_level = contract.access_level if contract is not None else "unknown"
            approval = build_pending_approval(
                ctx=ctx,
                trace_id=trace_id,
                agent_id=agent_id,
                tool_name=tool_name,
                tool_arguments=args,
                reason=f"tool '{tool_name}' (access_level={access_level}) requires human approval",
            )
            if approval_store is not None:
                await approval_store.save(approval)
            if captured_approvals is not None:
                captured_approvals.append(approval)
            return ToolResult(
                ok=False,
                tool_name=tool_name,
                error=f"pending_approval:{approval.approval_id}",
                error_kind="forbidden_policy",
                metadata={"pending_approval": approval.model_dump()},
            )
        return await base_runner(tool_name, args, ctx)

    return _wrapped


async def resolve_hitl_decision(
    req: ResumeRequest,
    *,
    approval_store: RedisApprovalStore,
    tool_runner: ToolRunnerFn,
) -> ResumeResponse:
    #//- xử lý quyết định approve/reject: approve mới chạy đúng tool với args đã lưu, reject thì hủy gọn
    approval = await approval_store.claim_decision(req)

    if req.decision == "reject":
        note = req.comment.strip()
        reply = f"Đã hủy thực thi công cụ '{approval.tool_name}' theo yêu cầu từ chối."
        if note:
            reply = f"{reply} Lý do: {note}."
        return ResumeResponse(
            approval_id=approval.approval_id,
            status="rejected",
            tool_name=approval.tool_name,
            tool_ok=False,
            reply=reply,
            decided_at=approval.decided_at,
            decided_by=approval.decided_by,
        )

    #//- dựng lại đúng ExecutionContext theo bản ghi đã lưu (chỉ chạy đúng tool_name + tool_arguments đã duyệt, không lưu token/secret)
    ctx = ExecutionContext(
        project_code=approval.project_code,
        tenant_id=approval.tenant_id,
        session_id=approval.session_id,
        user_id=approval.user_id,
        staff_id=approval.staff_id,
    )
    try:
        result = await tool_runner(approval.tool_name, approval.tool_arguments, ctx)
    except Exception as exc:
        err_msg = f"{type(exc).__name__}: {exc}"
        return ResumeResponse(
            approval_id=approval.approval_id,
            status="approved",
            tool_name=approval.tool_name,
            tool_ok=False,
            reply=f"Đã phê duyệt nhưng thực thi '{approval.tool_name}' gặp lỗi: {type(exc).__name__}.",
            error=err_msg,
            decided_at=approval.decided_at,
            decided_by=approval.decided_by,
        )

    if not result.ok:
        err_msg = compress_tool_output(
            result.error or f"tool '{approval.tool_name}' failed ({result.error_kind})",
            max_chars=500,
        )
        return ResumeResponse(
            approval_id=approval.approval_id,
            status="approved",
            tool_name=approval.tool_name,
            tool_ok=False,
            reply=f"Đã phê duyệt nhưng công cụ '{approval.tool_name}' thất bại: {err_msg}",
            error=err_msg,
            decided_at=approval.decided_at,
            decided_by=approval.decided_by,
        )

    summary = compress_tool_output(result.output, max_chars=2000)
    reply = (
        f"Đã phê duyệt và thực thi thành công '{approval.tool_name}'. Kết quả: {summary}"
        if summary
        else f"Đã phê duyệt và thực thi thành công '{approval.tool_name}'."
    )
    return ResumeResponse(
        approval_id=approval.approval_id,
        status="approved",
        tool_name=approval.tool_name,
        tool_ok=True,
        reply=reply,
        decided_at=approval.decided_at,
        decided_by=approval.decided_by,
    )
