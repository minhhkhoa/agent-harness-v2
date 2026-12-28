#//- built-in tool search_rag, chitchat guardrail và pre-rag retriever dùng chung knowledge client (slice 8)
from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from app.core.context import ExecutionContext
from app.core.enums import IntentType, RagSkipReason
from app.knowledge.contract import KnowledgeClient, KnowledgeSearchResult
from app.routing.intent_router import IntentRouter

logger = logging.getLogger("agent_server.tools.builtin.rag_tool")

PreRagRetrieverFn = Callable[[str, ExecutionContext], Awaitable[str | None]]

_DEFAULT_INTENT_ROUTER: IntentRouter | None = None


def _get_intent_router(intent_router: IntentRouter | None) -> IntentRouter:
    #//- tái sử dụng instance IntentRouter để không biên dịch lại bộ regex mỗi lượt
    global _DEFAULT_INTENT_ROUTER
    if intent_router is not None:
        return intent_router
    if _DEFAULT_INTENT_ROUTER is None:
        _DEFAULT_INTENT_ROUTER = IntentRouter()
    return _DEFAULT_INTENT_ROUTER


def is_chitchat_query(
    query: str,
    ctx: ExecutionContext,
    *,
    intent_router: IntentRouter | None = None,
    min_confidence: float = 0.7,
) -> bool:
    #//- kiểm tra câu chào hỏi/xã giao dựa trên IntentRouter đa ngôn ngữ để khỏi bắn rag vô ích
    cleaned = (query or "").strip()
    if not cleaned:
        return True
    router = _get_intent_router(intent_router)
    decision = router.route(cleaned, ctx=ctx)
    return decision.intent == IntentType.CHITCHAT and decision.confidence >= min_confidence


async def search_rag(
    query: str,
    ctx: ExecutionContext,
    *,
    knowledge_client: KnowledgeClient | None = None,
    dataset_ids: list[str] | None = None,
    top_k: int | None = None,
    intent_router: IntentRouter | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    #//- thực thi tìm kiếm tri thức nội bộ qua KnowledgeClient duy nhất, có chitchat guardrail
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return {
            "query": query,
            "content": "",
            "chunks": [],
            "dataset_ids": [],
            "sources": [],
            "cache_hit": False,
            "healed_dataset_ids": {},
            "skipped_reason": RagSkipReason.EMPTY_QUERY,
            "latency_ms": 0.0,
        }

    if is_chitchat_query(cleaned_query, ctx, intent_router=intent_router):
        logger.info(
            "[search_rag] bỏ qua do chitchat guardrail project=%s tenant=%s",
            ctx.project_code,
            ctx.tenant_id,
        )
        return {
            "query": cleaned_query,
            "content": "",
            "chunks": [],
            "dataset_ids": [],
            "sources": [],
            "cache_hit": False,
            "healed_dataset_ids": {},
            "skipped_reason": RagSkipReason.CHITCHAT,
            "latency_ms": 0.0,
        }

    if knowledge_client is None:
        return {
            "query": cleaned_query,
            "content": "",
            "chunks": [],
            "dataset_ids": [],
            "sources": [],
            "cache_hit": False,
            "healed_dataset_ids": {},
            "skipped_reason": RagSkipReason.NOT_CONFIGURED,
            "latency_ms": 0.0,
        }

    result: KnowledgeSearchResult = await knowledge_client.search(
        ctx,
        cleaned_query,
        dataset_ids=dataset_ids,
        top_k=top_k,
        use_cache=use_cache,
    )
    sources: list[str] = []
    for chunk in result.chunks:
        src = chunk.document_name or chunk.dataset_name or chunk.dataset_id
        if src and src not in sources:
            sources.append(src)

    return {
        "query": result.query,
        "content": result.format_for_prompt(),
        "chunks": [c.model_dump() for c in result.chunks],
        "dataset_ids": result.dataset_ids,
        "sources": sources,
        "cache_hit": result.cache_hit,
        "healed_dataset_ids": result.healed_dataset_ids,
        "skipped_reason": result.skipped_reason,
        "latency_ms": result.latency_ms,
    }


def build_pre_rag_retriever(
    knowledge_client: KnowledgeClient,
    *,
    intent_router: IntentRouter | None = None,
    max_chars: int = 4000,
) -> PreRagRetrieverFn:
    #//- tạo callback knowledge_retriever tương thích trực tiếp với pre_rag_node trong graph_builder
    router = _get_intent_router(intent_router)

    async def _retrieve(query: str, ctx: ExecutionContext) -> str | None:
        if is_chitchat_query(query, ctx, intent_router=router):
            logger.info(
                "[pre_rag] skip chitchat trace=%s project=%s tenant=%s",
                ctx.trace_id,
                ctx.project_code,
                ctx.tenant_id,
            )
            return None
        result = await knowledge_client.search(ctx, query)
        formatted = result.format_for_prompt(max_chars=max_chars).strip()
        return formatted or None

    return _retrieve
