#//- kiểm thử tích hợp built-in tool search_rag, chitchat guardrail và pre-rag retriever (slice 8 - phần 3)
from __future__ import annotations

from typing import Any

import pytest

from app.core.context import ExecutionContext
from app.knowledge.contract import KnowledgeChunk, KnowledgeSearchResult
from app.tools.builtin import (
    build_pre_rag_retriever,
    is_chitchat_query,
    register_builtin_tools,
)
from app.tools.registry import ToolRegistry


class _FakeKnowledgeClient:
    #//- giả lập KnowledgeClient ghi nhận số lần gọi search để kiểm tra chitchat guardrail
    def __init__(self, chunks: list[KnowledgeChunk] | None = None, cache_hit: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self._chunks = chunks if chunks is not None else []
        self._cache_hit = cache_hit

    async def search(
        self,
        ctx: ExecutionContext,
        query: str,
        dataset_ids: list[str] | None = None,
        top_k: int | None = None,
        *,
        use_cache: bool = True,
    ) -> KnowledgeSearchResult:
        self.calls.append(
            {
                "project_code": ctx.project_code,
                "tenant_id": ctx.tenant_id,
                "query": query,
                "dataset_ids": dataset_ids,
                "top_k": top_k,
                "use_cache": use_cache,
            }
        )
        return KnowledgeSearchResult(
            query=query,
            chunks=self._chunks,
            dataset_ids=dataset_ids or ["ds_1"],
            cache_hit=self._cache_hit,
        )

    async def health(self) -> bool:
        return True

    async def close(self) -> None:
        return None


def _ctx(project: str = "demo", tenant: str = "loc_01") -> ExecutionContext:
    return ExecutionContext(
        project_code=project,
        tenant_id=tenant,
        session_id="s1",
        trace_id="t1",
        channel="web",
    )


def test_search_rag_contract_registered_with_read_access() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry, knowledge_client=_FakeKnowledgeClient())
    contract = registry.get_tool("search_rag", _ctx())
    assert contract is not None
    assert contract.access_level == "read"
    assert contract.source == "builtin"
    assert contract.execution_mode == "local"


@pytest.mark.asyncio
@pytest.mark.parametrize("greeting", ["xin chào", "hello", "chào bạn", "hi", "cảm ơn bạn"])
async def test_search_rag_blocks_chitchat_without_calling_client(greeting: str) -> None:
    fake = _FakeKnowledgeClient(
        chunks=[KnowledgeChunk(chunk_id="c1", content="không được trả về", score=0.9, dataset_id="ds_1")]
    )
    registry = ToolRegistry()
    register_builtin_tools(registry, knowledge_client=fake)

    assert is_chitchat_query(greeting, _ctx()) is True
    result = await registry.execute("search_rag", {"query": greeting}, _ctx())
    assert result.ok is True
    assert result.output["skipped_reason"] == "chitchat"
    assert result.output["chunks"] == []
    assert fake.calls == []


@pytest.mark.asyncio
async def test_search_rag_returns_formatted_chunks_and_sources() -> None:
    fake = _FakeKnowledgeClient(
        chunks=[
            KnowledgeChunk(
                chunk_id="c1",
                content="Gói tiêu chuẩn có giá 200.000đ/tháng.",
                score=0.92,
                dataset_id="ds_pricing",
                document_name="bang-gia.pdf",
            ),
            KnowledgeChunk(
                chunk_id="c2",
                content="Thời gian áp dụng từ 01/01.",
                score=0.81,
                dataset_id="ds_pricing",
                document_name="bang-gia.pdf",
            ),
        ],
        cache_hit=True,
    )
    registry = ToolRegistry()
    register_builtin_tools(registry, knowledge_client=fake)

    result = await registry.execute(
        "search_rag",
        {"query": "Bảng giá gói tiêu chuẩn là bao nhiêu?", "dataset_ids": ["ds_pricing"], "top_k": 3},
        _ctx(),
    )
    assert result.ok is True
    assert len(fake.calls) == 1
    assert fake.calls[0]["tenant_id"] == "loc_01"
    assert fake.calls[0]["dataset_ids"] == ["ds_pricing"]
    assert fake.calls[0]["top_k"] == 3
    assert result.output["cache_hit"] is True
    assert result.output["sources"] == ["bang-gia.pdf"]
    assert "200.000đ/tháng" in result.output["content"]
    assert len(result.output["chunks"]) == 2


@pytest.mark.asyncio
async def test_search_rag_fail_soft_when_client_not_configured() -> None:
    registry = ToolRegistry()
    register_builtin_tools(registry, knowledge_client=None)

    result = await registry.execute("search_rag", {"query": "Chính sách hoàn tiền?"}, _ctx())
    assert result.ok is True
    assert result.output["skipped_reason"] == "not_configured"
    assert result.output["chunks"] == []


@pytest.mark.asyncio
async def test_pre_rag_retriever_skips_chitchat_and_loads_knowledge() -> None:
    fake = _FakeKnowledgeClient(
        chunks=[
            KnowledgeChunk(
                chunk_id="k1",
                content="Cửa hàng mở cửa từ 8h đến 21h hằng ngày.",
                score=0.88,
                dataset_id="ds_faq",
                document_name="faq.pdf",
            )
        ]
    )
    retriever = build_pre_rag_retriever(fake)

    skipped = await retriever("xin chào", _ctx())
    assert skipped is None
    assert fake.calls == []

    loaded = await retriever("Giờ mở cửa của cửa hàng?", _ctx())
    assert loaded is not None
    assert "8h đến 21h" in loaded
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_pipeline_direct_agent_injects_pre_rag_in_sync_and_stream() -> None:
    from app.core.schemas import AgentMetadata, EcosystemResponse
    from app.llm.contract import LLMChunk, LLMResponse
    from app.runtime.pipeline import ExecutionPipeline
    from app.runtime.schemas import ChatRequest

    captured_sync_messages: list[dict[str, Any]] = []
    captured_stream_messages: list[dict[str, Any]] = []

    class _StubRegistry:
        async def get_ecosystem(self, project_code: str, tenant_id: str = "default") -> EcosystemResponse:
            return EcosystemResponse(
                project_code=project_code,
                tenant_id=tenant_id,
                agents=[
                    AgentMetadata(
                        id="faq_agent",
                        name="FAQ Agent",
                        description="Trả lời chính sách",
                        system_prompt="Bạn là trợ lý chính sách.",
                        access_level="PUBLIC",
                        tenant_id="default",
                    )
                ],
                tools=[],
                rag_datasets=[],
            )

    class _StubGateway:
        async def invoke(self, messages, tools=None, context=None, feature="default"):
            captured_sync_messages.extend(messages)
            return LLMResponse(content="Gói tiêu chuẩn giá 299.000đ/tháng.", model="stub")

        async def stream(self, messages, tools=None, context=None, feature="default"):
            captured_stream_messages.extend(messages)
            yield LLMChunk(delta="Gói tiêu chuẩn giá 299.000đ/tháng.", model="stub")

    fake_knowledge = _FakeKnowledgeClient(
        chunks=[
            KnowledgeChunk(
                chunk_id="p1",
                content="Gói tiêu chuẩn giá 299.000đ/tháng.",
                score=0.95,
                dataset_id="ds_pricing",
                document_name="bang-gia.pdf",
            )
        ]
    )
    pipeline = ExecutionPipeline(
        registry=_StubRegistry(),  # type: ignore[arg-type]
        llm_gateway=_StubGateway(),  # type: ignore[arg-type]
        knowledge_retriever=build_pre_rag_retriever(fake_knowledge),
    )

    req = ChatRequest(
        project_code="demo",
        tenant_id="default",
        session_id="s-pre-rag",
        message="Chính sách giá gói tiêu chuẩn là bao nhiêu?",
    )
    sync_res = await pipeline.run_sync(req)
    assert "299.000đ" in sync_res.reply
    assert any("299.000đ/tháng" in str(m.get("content", "")) for m in captured_sync_messages)

    events = [ev async for ev in pipeline.run_stream(req)]
    assert any(ev.event == "delta" and "299.000đ" in str(ev.data.get("delta", "")) for ev in events)
    assert any("299.000đ/tháng" in str(m.get("content", "")) for m in captured_stream_messages)
