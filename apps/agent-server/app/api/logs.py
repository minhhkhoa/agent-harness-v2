#//- api quan sát trace, raw console logs, sse log stream và giao diện /logs có auth riêng
import asyncio
import hmac
import json
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from app.core.config import Settings, get_settings
from app.core.errors import AuthError, NotFoundError
from app.observability.log_buffer import InMemoryLogBuffer, LogEntry
from app.observability.trace import InMemoryTraceStore, TraceRecord

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

router = APIRouter(tags=["logs"])


def _extract_bearer(authorization: str | None) -> str | None:
    #//- tách token từ header authorization dạng bearer
    if not authorization:
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def verify_logs_api_key(
    authorization: str | None = Header(default=None),
    x_logs_api_key: str | None = Header(default=None, alias="x-logs-api-key"),
    settings: Settings = Depends(get_settings),
) -> str:
    #//- xác thực riêng cho rest api logs, chỉ chấp nhận header để tránh lộ key qua url/access log
    expected_key = settings.require_logs_api_key()
    provided = _extract_bearer(authorization) or (x_logs_api_key.strip() if x_logs_api_key else None)
    if not provided or not hmac.compare_digest(provided, expected_key):
        raise AuthError("invalid or missing logs api key")
    return provided


def verify_logs_stream_api_key(
    authorization: str | None = Header(default=None),
    x_logs_api_key: str | None = Header(default=None, alias="x-logs-api-key"),
    token: str | None = Query(default=None),
    settings: Settings = Depends(get_settings),
) -> str:
    #//- chỉ riêng endpoint sse cho phép query ?token= vì EventSource không gửi được custom header
    expected_key = settings.require_logs_api_key()
    provided = (
        _extract_bearer(authorization)
        or (x_logs_api_key.strip() if x_logs_api_key else None)
        or (token.strip() if token else None)
    )
    if not provided or not hmac.compare_digest(provided, expected_key):
        raise AuthError("invalid or missing logs api key")
    return provided


def _get_trace_store(request: Request) -> InMemoryTraceStore:
    #//- lấy InMemoryTraceStore từ app.state
    store: InMemoryTraceStore | None = getattr(request.app.state, "trace_store", None)
    if store is None:
        store = InMemoryTraceStore()
        request.app.state.trace_store = store
    return store


def _get_log_buffer(request: Request) -> InMemoryLogBuffer:
    #//- lấy InMemoryLogBuffer từ app.state
    buf: InMemoryLogBuffer | None = getattr(request.app.state, "log_buffer", None)
    if buf is None:
        buf = InMemoryLogBuffer()
        request.app.state.log_buffer = buf
    return buf


@router.get("/logs", response_class=HTMLResponse)
async def logs_dashboard() -> HTMLResponse:
    #//- dùng chung trang hợp nhất playground.html (js tự mở sẵn tab logs khi pathname là /logs)
    html_path = WEB_DIR / "playground.html"
    return HTMLResponse(content=html_path.read_text(encoding="utf-8"))


@router.get(
    "/api/logs/traces",
    response_model=list[TraceRecord],
    dependencies=[Depends(verify_logs_api_key)],
)
async def list_traces(
    request: Request,
    project_code: str | None = Query(default=None),
    tenant_id: str | None = Query(default=None),
    session_id: str | None = Query(default=None),
    search: str | None = Query(default=None),
    only_warnings: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=500),
) -> list[TraceRecord]:
    #//- liệt kê các trace gần nhất trong bộ nhớ, hỗ trợ lọc theo project, tenant, session, search và cảnh báo
    return _get_trace_store(request).list_recent(
        limit=limit,
        project_code=project_code,
        tenant_id=tenant_id,
        session_id=session_id,
        search=search,
        only_warnings=only_warnings,
    )


@router.get(
    "/api/logs/traces/{trace_id}",
    response_model=TraceRecord,
    dependencies=[Depends(verify_logs_api_key)],
)
async def get_trace_detail(trace_id: str, request: Request) -> TraceRecord:
    #//- trả chi tiết 1 trace kèm danh sách steps theo trace_id
    record = _get_trace_store(request).get_by_trace_id(trace_id)
    if record is None:
        raise NotFoundError(f"trace '{trace_id}' not found")
    return record


@router.get(
    "/api/logs/raw",
    response_model=list[LogEntry],
    dependencies=[Depends(verify_logs_api_key)],
)
async def list_raw_logs(
    request: Request,
    limit: int = Query(default=200, ge=1, le=500),
    session_id: str | None = Query(default=None),
) -> list[LogEntry]:
    #//- trả về các dòng raw console log gần nhất, hỗ trợ lọc theo session_id
    return _get_log_buffer(request).list_recent(limit=limit, session_id=session_id)


@router.delete(
    "/api/logs",
    dependencies=[Depends(verify_logs_api_key)],
)
async def clear_logs(request: Request) -> dict[str, str]:
    #//- xóa toàn bộ traces và raw console logs trong bộ nhớ ram
    _get_trace_store(request).clear()
    _get_log_buffer(request).clear()
    return {"status": "ok", "message": "Đã xóa toàn bộ bộ nhớ traces và logs."}


@router.get(
    "/api/logs/stream",
    dependencies=[Depends(verify_logs_stream_api_key)],
)
async def stream_raw_logs(request: Request) -> StreamingResponse:
    #//- phát sse log stream theo thời gian thực và luôn dọn subscriber trong finally
    log_buffer = _get_log_buffer(request)
    token = log_buffer.subscribe()
    _loop, queue = token

    async def _event_stream() -> AsyncIterator[str]:
        try:
            yield "event: ready\ndata: {\"status\": \"connected\"}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    entry = await asyncio.wait_for(queue.get(), timeout=15.0)
                    payload = json.dumps(entry.model_dump(), ensure_ascii=False)
                    yield f"event: log\ndata: {payload}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            log_buffer.unsubscribe(token)

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
