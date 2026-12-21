#//- api adapter cho chat đồng bộ (/api/agent/chat) và sse stream (/api/agent/stream)
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.core.errors import ConfigError
from app.core.security import verify_client_api_key
from app.runtime.pipeline import ExecutionPipeline
from app.runtime.schemas import ChatRequest, ChatResponse

router = APIRouter(
    prefix="/api/agent",
    tags=["chat"],
    dependencies=[Depends(verify_client_api_key)],
)


def get_pipeline(request: Request) -> ExecutionPipeline:
    #//- lấy ExecutionPipeline từ app.state, fail-fast nếu chưa khởi tạo registry/pipeline
    pipeline: ExecutionPipeline | None = getattr(request.app.state, "pipeline", None)
    if pipeline is None:
        raise ConfigError("execution pipeline is not configured; check REDIS_URL")
    return pipeline


@router.post("/chat", response_model=ChatResponse)
async def chat_sync(
    payload: ChatRequest,
    pipeline: ExecutionPipeline = Depends(get_pipeline),
) -> ChatResponse:
    #//- adapter đồng bộ bọc quanh execution pipeline duy nhất
    return await pipeline.run_sync(payload, mode="sync")


@router.post("/stream")
async def chat_stream(
    payload: ChatRequest,
    pipeline: ExecutionPipeline = Depends(get_pipeline),
) -> StreamingResponse:
    #//- adapter sse thời gian thực bọc quanh cùng 1 execution pipeline
    #//- kiểm tra sớm agent/rbac trước khi mở stream để lỗi 403/404 trả đúng http status code
    event_gen = pipeline.run_stream(payload, mode="stream")
    first_event = await event_gen.__anext__()

    async def _sse_bytes() -> AsyncIterator[str]:
        yield f"event: {first_event.event}\ndata: {json.dumps(first_event.data, ensure_ascii=False)}\n\n"
        async for ev in event_gen:
            yield f"event: {ev.event}\ndata: {json.dumps(ev.data, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        _sse_bytes(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
