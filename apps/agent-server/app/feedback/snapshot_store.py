#//- lưu và đọc snapshot trace lượt chạy trên redis, cô lập tuyệt đối theo project_code và tenant_id
import re

from redis.asyncio import Redis

from app.core.enums import DEFAULT_TENANT_ID
from app.core.errors import AppError
from app.feedback.schemas import TraceSnapshot

_INVALID_SEGMENT_RE = re.compile(r"[:\s]")
_DEFAULT_PREFIX = "agent_brain"
_DEFAULT_SNAPSHOT_TTL_SECONDS = 604800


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


def _snapshot_key(prefix: str, project_code: str, tenant_id: str, trace_id: str) -> str:
    project = _normalize_segment(project_code, "project_code")
    tenant = _normalize_segment(tenant_id, "tenant_id", allow_empty_default=DEFAULT_TENANT_ID)
    trace = _normalize_segment(trace_id, "trace_id")
    return f"{prefix}:{project}:{tenant}:trace_snapshot:{trace}"


async def save_trace_snapshot(
    redis_client: Redis,
    snapshot: TraceSnapshot,
    *,
    key_prefix: str = _DEFAULT_PREFIX,
    ttl_seconds: int = _DEFAULT_SNAPSHOT_TTL_SECONDS,
) -> str:
    #//- hàm độc lập lưu snapshot lượt chạy lên redis với ttl cấu hình động
    prefix = key_prefix.strip(":") or _DEFAULT_PREFIX
    key = _snapshot_key(prefix, snapshot.project_code, snapshot.tenant_id, snapshot.trace_id)
    payload = snapshot.model_dump_json()
    if ttl_seconds > 0:
        await redis_client.set(key, payload, ex=ttl_seconds)
    else:
        await redis_client.set(key, payload)
    return key


class RedisTraceSnapshotStore:
    #//- kho lưu trữ TraceSnapshot trên redis phục vụ gắn kết feedback sau khi log console xoay vòng
    def __init__(
        self,
        redis_client: Redis,
        key_prefix: str = _DEFAULT_PREFIX,
        ttl_seconds: int = _DEFAULT_SNAPSHOT_TTL_SECONDS,
    ) -> None:
        self._redis = redis_client
        self._prefix = key_prefix.strip(":") or _DEFAULT_PREFIX
        self._ttl_seconds = max(0, int(ttl_seconds))

    async def save_trace_snapshot(self, snapshot: TraceSnapshot) -> None:
        #//- lưu snapshot theo đúng (project_code, tenant_id, trace_id)
        await save_trace_snapshot(
            self._redis,
            snapshot,
            key_prefix=self._prefix,
            ttl_seconds=self._ttl_seconds,
        )

    async def get_trace_snapshot(
        self,
        project_code: str,
        tenant_id: str,
        trace_id: str,
    ) -> TraceSnapshot | None:
        #//- đọc snapshot đúng tenant, tuyệt đối không fallback chéo giữa tenant hoặc project
        key = _snapshot_key(self._prefix, project_code, tenant_id, trace_id)
        raw = await self._redis.get(key)
        if not raw:
            return None
        return TraceSnapshot.model_validate_json(raw)
