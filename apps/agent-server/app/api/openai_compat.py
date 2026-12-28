#//- api adapter tương thích chuẩn openai (/v1/models và /v1/chat/completions) có dedup lịch sử
import json
import time
from collections.abc import AsyncIterator
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse

from app.api.chat import get_pipeline
from app.core.enums import DEFAULT_TENANT_ID
from app.core.errors import AppError
from app.core.security import verify_client_api_key
from app.runtime.openai_dedup import SessionHistoryChecker, _select_new_messages, _session_has_history
from app.runtime.pipeline import ExecutionPipeline
from app.runtime.schemas import (
    ChatMessage,
    ChatRequest,
    OpenAIChatCompletionRequest,
    OpenAIModelItem,
    OpenAIModelListResponse,
)

router = APIRouter(
    prefix="/v1",
    tags=["openai-compat"],
    dependencies=[Depends(verify_client_api_key)],
)


def _get_history_checker(request: Request) -> SessionHistoryChecker | None:
    #//- lấy bộ kiểm tra lịch sử session từ app.state (sẽ gắn redis checkpointer ở slice 3)
    return getattr(request.app.state, "history_checker", None)


@router.get("/models", response_model=OpenAIModelListResponse)
async def list_models(
    project_code: str = Query(..., min_length=1),
    tenant_id: str = Query(default=DEFAULT_TENANT_ID),
    role_code: str | None = Query(default=None),
    is_staff: bool = Query(default=False),
    pipeline: ExecutionPipeline = Depends(get_pipeline),
) -> OpenAIModelListResponse:
    #//- trả về danh sách agent hợp lệ theo rbac dưới dạng model chuẩn openai
    req = ChatRequest(
        project_code=project_code,
        tenant_id=tenant_id,
        role_code=role_code,
        is_staff=is_staff,
        message="_list_models",
    )
    ctx = pipeline.build_context(req)
    agents = await pipeline.list_accessible_agents(ctx)
    return OpenAIModelListResponse(
        data=[OpenAIModelItem(id=agent.id) for agent in agents],
    )


@router.post("/chat/completions")
async def openai_chat_completions(
    payload: OpenAIChatCompletionRequest,
    request: Request,
    x_project_code: str | None = Header(default=None, alias="x-project-code"),
    x_tenant_id: str | None = Header(default=None, alias="x-tenant-id"),
    x_session_id: str | None = Header(default=None, alias="x-session-id"),
    x_role_code: str | None = Header(default=None, alias="x-role-code"),
    pipeline: ExecutionPipeline = Depends(get_pipeline),
):
    #//- ưu tiên trường body, sau đó mới đọc header để linh hoạt khi gọi qua openai sdk
    project_code = (payload.project_code or x_project_code or "").strip()
    if not project_code:
        raise AppError("missing required project_code (body or x-project-code header)", status_code=400, code="bad_request")

    tenant_id = (payload.tenant_id or x_tenant_id or DEFAULT_TENANT_ID).strip() or DEFAULT_TENANT_ID
    session_id = (payload.session_id or x_session_id or uuid4().hex).strip()
    role_code = (payload.role_code or x_role_code or None)

    normalized_messages = [
        ChatMessage(role=m.role, content=m.extract_text(), name=m.name)
        for m in payload.messages
    ]
    probe_req = ChatRequest(
        project_code=project_code,
        tenant_id=tenant_id,
        agent_id=payload.model,
        session_id=session_id,
        user_id=payload.user,
        role_code=role_code,
        is_staff=payload.is_staff,
        allowed_agent_ids=payload.allowed_agent_ids,
        channel=payload.channel,
        message="_probe",
    )
    ctx = pipeline.build_context(probe_req)
    has_history = await _session_has_history(ctx, _get_history_checker(request))
    selected = _select_new_messages(normalized_messages, has_history)
    if not selected:
        raise AppError("no valid user message found after filtering system messages", status_code=400, code="bad_request")

    latest_user_text = ""
    history_slice: list[ChatMessage] = []
    if len(selected) == 1:
        latest_user_text = selected[0].content
    else:
        history_slice = selected[:-1]
        latest_user_text = selected[-1].content

    if not latest_user_text.strip():
        raise AppError("latest user message must not be empty", status_code=400, code="bad_request")

    chat_req = ChatRequest(
        project_code=project_code,
        tenant_id=tenant_id,
        agent_id=payload.model,
        session_id=session_id,
        user_id=payload.user,
        role_code=role_code,
        is_staff=payload.is_staff,
        allowed_agent_ids=payload.allowed_agent_ids,
        channel=payload.channel,
        message=latest_user_text,
        history=history_slice,
    )

    if not payload.stream:
        res = await pipeline.run_sync(chat_req, mode="openai")
        return {
            "id": f"chatcmpl-{res.trace_id}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": res.agent_id,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": res.reply},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": res.usage.prompt_tokens,
                "completion_tokens": res.usage.completion_tokens,
                "total_tokens": res.usage.total_tokens,
            },
            "trace_id": res.trace_id,
        }

    #//- kiểm tra agent/rbac trước khi mở sse stream chuẩn openai
    event_gen = pipeline.run_stream(chat_req, mode="openai_stream")
    first_event = await event_gen.__anext__()
    completion_id = f"chatcmpl-{first_event.data.get('trace_id', uuid4().hex)}"
    created_ts = int(time.time())
    model_id = str(first_event.data.get("agent_id") or payload.model or "default")

    async def _openai_sse() -> AsyncIterator[str]:
        #//- phát role chunk đầu tiên theo quy ước OpenAI SSE
        first_chunk = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created_ts,
            "model": model_id,
            "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(first_chunk, ensure_ascii=False)}\n\n"

        async for ev in event_gen:
            if ev.event == "delta":
                delta_chunk = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created_ts,
                    "model": model_id,
                    "choices": [{"index": 0, "delta": {"content": ev.data.get("delta", "")}, "finish_reason": None}],
                }
                yield f"data: {json.dumps(delta_chunk, ensure_ascii=False)}\n\n"
            elif ev.event == "done":
                done_chunk = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created_ts,
                    "model": model_id,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
                yield f"data: {json.dumps(done_chunk, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            elif ev.event == "error":
                err_chunk = {"error": {"message": ev.data.get("message", "stream error")}}
                yield f"data: {json.dumps(err_chunk, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"

    return StreamingResponse(
        _openai_sse(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )
