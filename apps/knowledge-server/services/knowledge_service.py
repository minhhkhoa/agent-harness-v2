import asyncio
from typing import Optional
from loguru import logger

from core.config import settings
from core.db import update_document_progress, update_document_rag_id
from parsers.document_parser import DocumentParser
from normalizer.hybrid_engine import HybridEngine
from ragflow.client import RAGFlowClient


class KnowledgeService:
    #//- dịch vụ điều phối toàn bộ chu trình xử lý bóc tách, chuẩn hóa và nạp tài liệu vào ragflow
    def __init__(self):
        self.parser = DocumentParser()
        self.normalizer = HybridEngine()
        self.ragflow = RAGFlowClient()

    async def ingest_document_background(
        self,
        record_id: str,
        dataset_id: str,
        filename: str,
        file_bytes: bytes,
    ):
        logger.info(
            f"[INGESTION] Bắt đầu xử lý ngầm cho tài liệu '{filename}' (record_id={record_id})."
        )
        try:
            #//- cập nhật trạng thái sang parsing (10%)
            update_document_progress(record_id, status="PARSING", progress=0.1)

            #//- bóc tách đa định dạng bất đồng bộ (35%)
            logger.info(
                f"[INGESTION] Đang bóc tách file '{filename}'..."
            )
            raw_markdown = await self.parser.parse_bytes(file_bytes, filename)
            update_document_progress(record_id, status="PARSING", progress=0.35)

            #//- chuẩn hóa ngữ cảnh qua dual-agent generator & verifier (65%)
            logger.info(f"[INGESTION] Đang chuẩn hóa ngữ cảnh qua Dual-Agent...")
            normalized_markdown = await self.normalizer.normalize(
                raw_markdown, filename
            )
            update_document_progress(record_id, status="PARSING", progress=0.65)

            #//- đẩy file markdown chuẩn hóa sang ragflow api (80%)
            logger.info(
                f"[INGESTION] Đang tải Markdown lên RAGFlow dataset {dataset_id}..."
            )
            upload_name = f"{filename}.md" if not filename.endswith(".md") else filename
            rag_doc_id = await self.ragflow.upload_document(
                dataset_id=dataset_id,
                filename=upload_name,
                content=normalized_markdown.encode("utf-8"),
            )
            update_document_rag_id(record_id, rag_doc_id)
            update_document_progress(record_id, status="PARSING", progress=0.8)

            #//- kích hoạt tiến trình băm chunk và embedding trên ragflow (90%)
            logger.info(
                f"[INGESTION] Kích hoạt phân tích chunk trên RAGFlow cho doc_id={rag_doc_id}..."
            )
            await self.ragflow.trigger_chunking(dataset_id, [rag_doc_id])
            update_document_progress(record_id, status="PARSING", progress=0.9)

            #//- kiểm tra trạng thái hoàn tất từ ragflow với cơ chế fail-fast và timeout từ settings (100%)
            chunk_count = 0
            token_count = 0
            poll_timeout = getattr(settings, "RAGFLOW_POLL_TIMEOUT", 90)
            poll_interval = getattr(settings, "RAGFLOW_POLL_INTERVAL", 2.0)
            max_loops = max(1, int(poll_timeout / poll_interval))

            for _ in range(max_loops):
                await asyncio.sleep(poll_interval)
                doc_info = await self.ragflow.get_document_info(dataset_id, rag_doc_id)
                if doc_info:
                    chunk_count = doc_info.get("chunk_count", 0)
                    token_count = doc_info.get("token_count", 0)
                    run_status = str(doc_info.get("run", "")).upper()
                    #//- fail-fast nếu ragflow báo lỗi phân tích
                    if run_status in ("FAIL", "FAILED", "ERROR", "4"):
                        err_msg = doc_info.get("error_msg") or "RAGFlow phân tích chunk thất bại"
                        raise RuntimeError(f"RAGFlow phân tích chunk thất bại: {err_msg}")
                    if run_status in ("DONE", "3", "SUCCESS") or chunk_count > 0:
                        break

            update_document_progress(
                record_id,
                status="INDEXED",
                progress=1.0,
                chunk_count=chunk_count,
                token_count=token_count,
            )
            logger.info(
                f"[INGESTION] Hoàn tất nạp tài liệu '{filename}' thành công (status=INDEXED)."
            )

        except Exception as e:
            logger.error(f"[INGESTION] Thất bại khi xử lý tài liệu '{filename}': {e}")
            update_document_progress(
                record_id,
                status="ERROR",
                progress=0.0,
                error_msg=str(e),
            )
