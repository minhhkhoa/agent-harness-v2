#//- contract lõi cho tầng knowledge & ragflow retrieval (slice 8)
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from app.core.context import ExecutionContext


class KnowledgeChunk(BaseModel):
    #//- một đoạn tri thức chuẩn hóa trả về từ ragflow hoặc knowledge-server
    chunk_id: str | None = Field(default=None, description="mã định danh đoạn tri thức")
    content: str = Field(..., description="nội dung văn bản của chunk")
    score: float = Field(default=0.0, description="điểm tương đồng do engine xếp hạng")
    dataset_id: str = Field(default="", description="id dataset nguồn chứa chunk")
    dataset_name: str | None = Field(default=None, description="tên dataset nguồn nếu có")
    document_id: str | None = Field(default=None, description="id tài liệu nguồn")
    document_name: str | None = Field(default=None, description="tên tài liệu nguồn")
    metadata: dict[str, Any] = Field(default_factory=dict, description="metadata bổ sung")


class KnowledgeSearchResult(BaseModel):
    #//- kết quả tổng hợp sau khi tìm kiếm song song nhiều dataset
    query: str = Field(..., description="câu truy vấn gốc")
    chunks: list[KnowledgeChunk] = Field(default_factory=list, description="danh sách chunk đã gộp và xếp hạng")
    dataset_ids: list[str] = Field(default_factory=list, description="danh sách dataset thực tế đã truy vấn")
    cache_hit: bool = Field(default=False, description="true nếu kết quả lấy từ redis rag cache")
    skipped_reason: str | None = Field(default=None, description="lý do bỏ qua tìm kiếm nếu có (vd: chitchat, no_datasets)")
    healed_dataset_ids: dict[str, str] = Field(
        default_factory=dict,
        description="ánh xạ dataset id cũ -> id mới khi self-healing kích hoạt",
    )
    latency_ms: float = Field(default=0.0, description="thời gian xử lý truy vấn (ms)")

    def format_for_prompt(self, max_chars: int = 4000) -> str:
        #//- định dạng gọn các chunk tri thức để nạp vào prompt hoặc kết quả tool search_rag
        if not self.chunks:
            return ""
        parts: list[str] = []
        used = 0
        for idx, chunk in enumerate(self.chunks, start=1):
            source = chunk.document_name or chunk.dataset_name or chunk.dataset_id or "knowledge"
            block = f"[{idx}] ({source}, score={chunk.score:.2f})\n{chunk.content.strip()}"
            if used + len(block) > max_chars and parts:
                break
            parts.append(block)
            used += len(block)
        return "\n\n".join(parts)


@runtime_checkable
class KnowledgeClient(Protocol):
    #//- giao thức duy nhất để agent-server giao tiếp với ragflow / knowledge-server
    async def search(
        self,
        ctx: ExecutionContext,
        query: str,
        dataset_ids: list[str] | None = None,
        top_k: int | None = None,
        *,
        use_cache: bool = True,
    ) -> KnowledgeSearchResult:
        #//- tìm kiếm tri thức cô lập theo project_code và tenant_id trong ctx
        ...

    async def health(self) -> bool:
        #//- kiểm tra khả năng kết nối tới ragflow hoặc knowledge-server
        ...

    async def close(self) -> None:
        #//- đóng connection pool sạch sẽ khi shutdown ứng dụng
        ...
