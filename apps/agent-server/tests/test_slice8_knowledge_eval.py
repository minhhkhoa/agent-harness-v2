#//- kiểm thử eval KNOWLEDGE (10 câu số liệu + 5 câu chào hỏi không bắn RAG) cho slice 8 phần 4
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.context import ExecutionContext
from app.knowledge.contract import KnowledgeChunk, KnowledgeSearchResult
from app.tools.builtin import register_builtin_tools
from app.tools.registry import ToolRegistry
from evals.schemas import EvalCase

_DATASET_PATH = Path(__file__).resolve().parent.parent / "evals" / "datasets" / "slice8_knowledge_15.jsonl"

_CORPUS_BY_ID: dict[str, str] = {
    "s8_know_01": "Bảng giá mới nhất: gói Tiêu Chuẩn có mức giá 299.000đ/tháng đã bao gồm VAT.",
    "s8_know_02": "Gói Doanh Nghiệp hỗ trợ tối đa 50 người dùng trên cùng một workspace.",
    "s8_know_03": "Miễn phí vận chuyển toàn quốc cho đơn hàng có giá trị từ 500.000đ trở lên.",
    "s8_know_04": "Tất cả thiết bị phần cứng được bảo hành chính hãng trong 24 tháng.",
    "s8_know_05": "Khách hàng được phép yêu cầu hoàn tiền và trả hàng trong vòng 14 ngày.",
    "s8_know_06": "Cam kết SLA thời gian phản hồi ban đầu cho sự cố nghiêm trọng là 30 phút.",
    "s8_know_07": "Khi thanh toán theo chu kỳ năm, khách hàng nhận mức chiết khấu 15%.",
    "s8_know_08": "Bộ phận hỗ trợ kỹ thuật làm việc từ 8h00 đến 21h00 tất cả các ngày.",
    "s8_know_09": "Hệ thống API áp dụng rate limit mặc định là 120 request/phút cho mỗi key.",
    "s8_know_10": "Phí gia hạn tên miền chuẩn theo bảng giá hiện hành là 350.000đ/năm.",
}


class _CorpusKnowledgeClient:
    #//- giả lập knowledge client trả đúng chunk theo corpus và đếm số lần gọi search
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
        matched_chunks: list[KnowledgeChunk] = []
        for case_id, content in _CORPUS_BY_ID.items():
            #//- map theo case đang chạy thông qua attribute nội bộ nếu có
            if getattr(self, "_current_case_id", None) == case_id:
                matched_chunks.append(
                    KnowledgeChunk(
                        chunk_id=f"chunk_{case_id}",
                        content=content,
                        score=0.95,
                        dataset_id="ds_eval",
                        document_name="policy_2026.pdf",
                    )
                )
        return KnowledgeSearchResult(query=query, chunks=matched_chunks, dataset_ids=["ds_eval"])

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
    knowledge_cases = [c for c in cases if c.expected_intent == "KNOWLEDGE"]
    chitchat_cases = [c for c in cases if c.expected_intent == "CHITCHAT"]
    assert len(knowledge_cases) == 10
    assert len(chitchat_cases) == 5

    fake_client = _CorpusKnowledgeClient()
    registry = ToolRegistry()
    register_builtin_tools(registry, knowledge_client=fake_client)

    #//- 10 câu hỏi tri thức phải gọi RAG và trả đúng số liệu
    for case in knowledge_cases:
        fake_client._current_case_id = case.id  # type: ignore[attr-defined]
        ctx = ExecutionContext(
            project_code=case.project_code,
            tenant_id=case.tenant_id,
            session_id=f"eval-{case.id}",
            trace_id=f"trace-{case.id}",
            channel="web",
        )
        res = await registry.execute("search_rag", {"query": case.query}, ctx)
        assert res.ok is True, case.id
        assert case.expected_answer is not None
        assert case.expected_answer in res.output["content"], f"{case.id}: thiếu {case.expected_answer}"

    assert len(fake_client.called_queries) == 10

    #//- 5 câu chào hỏi phải bị guardrail chặn và KHÔNG bắn request RAG
    for case in chitchat_cases:
        ctx = ExecutionContext(
            project_code=case.project_code,
            tenant_id=case.tenant_id,
            session_id=f"eval-{case.id}",
            trace_id=f"trace-{case.id}",
            channel="web",
        )
        res = await registry.execute("search_rag", {"query": case.query}, ctx)
        assert res.ok is True, case.id
        assert res.output["skipped_reason"] == "chitchat", case.id

    assert len(fake_client.called_queries) == 10
