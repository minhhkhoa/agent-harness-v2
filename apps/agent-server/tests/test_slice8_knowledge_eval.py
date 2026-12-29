#//- kiểm thử eval KNOWLEDGE (10 câu số liệu + 5 câu chào hỏi không bắn RAG) qua IntentRouter, ToolFilter và search_rag thật
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.core.context import ExecutionContext
from app.core.enums import BuiltinToolName, IntentType
from app.knowledge.contract import KnowledgeChunk, KnowledgeSearchResult
from app.routing.tool_filter import DynamicToolFilter
from app.tools.builtin import register_builtin_tools
from app.tools.builtin.executor import get_builtin_tool_contracts
from app.tools.registry import ToolRegistry
from evals.schemas import EvalCase

_DATASET_PATH = Path(__file__).resolve().parent.parent / "evals" / "datasets" / "slice8_knowledge_15.jsonl"

_CORPUS_DOCS: list[tuple[str, str]] = [
    ("doc_01", "Bảng giá mới nhất: gói Tiêu Chuẩn có mức giá 299.000đ/tháng đã bao gồm VAT."),
    ("doc_02", "Tài liệu quy định gói Doanh Nghiệp hỗ trợ tối đa 50 người dùng trên cùng một workspace."),
    ("doc_03", "Chính sách miễn phí vận chuyển toàn quốc cho đơn hàng có giá trị từ 500.000đ trở lên."),
    ("doc_04", "Thời hạn bảo hành sản phẩm và thiết bị phần cứng chính hãng theo quy định là 24 tháng."),
    ("doc_05", "Điều khoản hoàn tiền cho phép khách hàng trả hàng và yêu cầu hoàn tiền trong vòng 14 ngày."),
    ("doc_06", "Cam kết SLA thời gian phản hồi sự cố mức nghiêm trọng ban đầu là 30 phút."),
    ("doc_07", "Mức chiết khấu khi thanh toán theo năm trong tài liệu là 15%."),
    ("doc_08", "Chính sách giờ làm việc của bộ phận hỗ trợ kỹ thuật là từ 8h00 đến 21h00 tất cả các ngày."),
    ("doc_09", "Tài liệu API quy định giới hạn rate limit mặc định là 120 request/phút cho mỗi key."),
    ("doc_10", "Phí gia hạn tên miền chuẩn theo bảng giá mới nhất hiện hành là 350.000đ/năm."),
]

_WORD_RE = re.compile(r"\w+", re.UNICODE)


def _tokenize(text: str) -> set[str]:
    return {tok for tok in _WORD_RE.findall((text or "").lower()) if len(tok) >= 2}


class _CorpusKnowledgeClient:
    #//- giả lập knowledge client chấm điểm overlap thật theo query thay vì hardcode theo case_id
    def __init__(self) -> None:
        self.called_queries: list[str] = []

    async def search(
        self,
        ctx: ExecutionContext,
        query: str,
        dataset_ids: list[str] | None = None,
        top_k: int | None = None,
        *,
        use_cache: bool = True,
    ) -> KnowledgeSearchResult:
        self.called_queries.append(query)
        q_tokens = _tokenize(query)
        scored: list[KnowledgeChunk] = []
        for doc_id, content in _CORPUS_DOCS:
            d_tokens = _tokenize(content)
            overlap = len(q_tokens & d_tokens)
            if overlap == 0:
                continue
            score = round(overlap / max(1, len(q_tokens)), 4)
            scored.append(
                KnowledgeChunk(
                    chunk_id=f"chunk_{doc_id}",
                    content=content,
                    score=score,
                    dataset_id="ds_eval",
                    document_name="policy_2026.pdf",
                )
            )
        scored.sort(key=lambda c: c.score, reverse=True)
        limit = max(1, int(top_k or 3))
        return KnowledgeSearchResult(query=query, chunks=scored[:limit], dataset_ids=["ds_eval"])

    async def health(self) -> bool:
        return True

    async def close(self) -> None:
        return None


def _load_cases() -> list[EvalCase]:
    lines = [line.strip() for line in _DATASET_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [EvalCase.model_validate(json.loads(line)) for line in lines]


@pytest.mark.asyncio
async def test_slice8_knowledge_eval_10_facts_and_5_chitchat_guardrail() -> None:
    cases = _load_cases()
    knowledge_cases = [c for c in cases if c.expected_intent == IntentType.KNOWLEDGE]
    chitchat_cases = [c for c in cases if c.expected_intent == IntentType.CHITCHAT]
    assert len(knowledge_cases) == 10
    assert len(chitchat_cases) == 5

    fake_client = _CorpusKnowledgeClient()
    registry = ToolRegistry()
    register_builtin_tools(registry, knowledge_client=fake_client)
    tool_filter = DynamicToolFilter()
    builtin_contracts = get_builtin_tool_contracts()

    #//- 10 câu hỏi tri thức phải được router chọn search_rag, gọi RAG thật theo query và trả đúng số liệu
    for case in knowledge_cases:
        ctx = ExecutionContext(
            project_code=case.project_code,
            tenant_id=case.tenant_id,
            session_id=f"eval-{case.id}",
            trace_id=f"trace-{case.id}",
            channel="web",
        )
        decision, filtered = tool_filter.filter(case.query, ctx=ctx, tools=builtin_contracts)
        assert decision.intent == IntentType.KNOWLEDGE, f"{case.id}: intent={decision.intent}"
        assert BuiltinToolName.SEARCH_RAG in filtered.selected_tools, f"{case.id}: thiếu search_rag"

        res = await registry.execute(BuiltinToolName.SEARCH_RAG, {"query": case.query, "top_k": 1}, ctx)
        assert res.ok is True, case.id
        assert case.expected_answer is not None
        assert case.expected_answer in res.output["content"], f"{case.id}: thiếu {case.expected_answer}"

    assert len(fake_client.called_queries) == 10

    #//- 5 câu chào hỏi phải ra intent CHITCHAT, 0 tools và bị guardrail chặn KHÔNG bắn request RAG
    for case in chitchat_cases:
        ctx = ExecutionContext(
            project_code=case.project_code,
            tenant_id=case.tenant_id,
            session_id=f"eval-{case.id}",
            trace_id=f"trace-{case.id}",
            channel="web",
        )
        decision, filtered = tool_filter.filter(case.query, ctx=ctx, tools=builtin_contracts)
        assert decision.intent == IntentType.CHITCHAT, f"{case.id}: intent={decision.intent}"
        assert filtered.selected_tools == [], f"{case.id}: chitchat không được chọn tool"

        res = await registry.execute(BuiltinToolName.SEARCH_RAG, {"query": case.query}, ctx)
        assert res.ok is True, case.id
        assert res.output["skipped_reason"] == "chitchat", case.id

    assert len(fake_client.called_queries) == 10
