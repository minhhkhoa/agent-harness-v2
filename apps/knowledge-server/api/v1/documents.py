from fastapi import APIRouter, Depends, Query, HTTPException, status, UploadFile, File
from fastapi.responses import StreamingResponse
import urllib.parse
import os
import io
from parsers.word_exporter import chunks_to_docx, chunks_to_raw_hash_docx
from parsers.document_parser import DocumentParser
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field

from core.security import verify_client_api_key
from core.db import (
    get_document_by_id,
    list_documents_by_tenant,
    get_dataset_by_tenant,
    get_dataset_by_id,
    delete_document_record,
    delete_dataset_record,
)
from core.redis_client import (
    get_dataset_ids_for_project,
    sync_dataset_to_redis,
    remove_dataset_from_redis,
)
from ragflow.client import RAGFlowClient

router = APIRouter()
ragflow = RAGFlowClient()


class RetrievalTestRequest(BaseModel):
    #//- schema dữ liệu yêu cầu thử nghiệm tìm kiếm ngữ nghĩa
    project_code: str = Field(..., description="Mã dự án")
    tenant_id: str = Field("default", description="Mã khách thuê / chi nhánh")
    question: str = Field(..., description="Câu hỏi hoặc cụm từ tìm kiếm")
    top_k: int = Field(4, description="Số lượng chunk tối đa")
    similarity_threshold: float = Field(0.2, description="Ngưỡng tương đồng tối thiểu (0.0 - 1.0)")
    vector_similarity_weight: float = Field(0.75, description="Trọng số vector cosine (0.0 - 1.0)")


@router.get("/documents")
async def list_documents(
    project_code: str = Query(..., description="Mã dự án"),
    tenant_id: str = Query("default", description="Mã khách thuê / chi nhánh"),
    _: str = Depends(verify_client_api_key),
):
    #//- tra cứu danh sách tài liệu thuộc dự án và tenant
    docs = list_documents_by_tenant(project_code=project_code, tenant_id=tenant_id)
    return {
        "success": True,
        "project_code": project_code,
        "tenant_id": tenant_id,
        "total": len(docs),
        "data": docs,
    }


@router.get("/documents/{document_id}/status")
async def get_document_status(
    document_id: str,
    _: str = Depends(verify_client_api_key),
):
    #//- tra cứu trạng thái và tiến độ xử lý của một tài liệu cụ thể
    doc = get_document_by_id(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy tài liệu có id '{document_id}'.",
        )

    return {
        "success": True,
        "data": doc,
    }


@router.get("/documents/{document_id}/chunks")
async def get_document_chunks_api(
    document_id: str,
    page: int = Query(1, ge=1, description="Số trang"),
    page_size: int = Query(30, ge=1, le=1000, description="Kích thước trang"),
    _: str = Depends(verify_client_api_key),
):
    #//- tra cứu chi tiết các khối cắt (chunks) kèm token và vị trí của tài liệu
    doc = get_document_by_id(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy tài liệu có id '{document_id}'.",
        )

    dataset_id = doc.get("dataset_id")
    rag_doc_id = doc.get("document_id")
    if not dataset_id or not rag_doc_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tài liệu chưa được liên kết với RAGFlow dataset.",
        )

    chunk_data = await ragflow.get_document_chunks(
        dataset_id=dataset_id,
        document_id=rag_doc_id,
        page=page,
        page_size=page_size,
    )

    return {
        "success": True,
        "document_id": document_id,
        "rag_doc_id": rag_doc_id,
        "dataset_id": dataset_id,
        "data": chunk_data,
    }


@router.get("/documents/{document_id}/download-word")
async def download_document_word_api(
    document_id: str,
    _: str = Depends(verify_client_api_key),
):
    #//- xuất nội dung tài liệu sau khi đã chuẩn hóa và cắt chunk thành file word docx
    doc = get_document_by_id(document_id)
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy tài liệu có id '{document_id}'.",
        )

    dataset_id = doc.get("dataset_id")
    rag_doc_id = doc.get("document_id")
    filename = doc.get("filename", "document")
    base_name = os.path.splitext(filename)[0]

    if not dataset_id or not rag_doc_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tài liệu chưa được liên kết với RAGFlow dataset.",
        )

    chunk_data = await ragflow.get_document_chunks(
        dataset_id=dataset_id,
        document_id=rag_doc_id,
        page=1,
        page_size=1024,
    )

    chunks_list = chunk_data.get("chunks", []) if chunk_data else []
    chunks_text = [
        c.get("content_with_weight") or c.get("content") or ""
        for c in chunks_list
        if (c.get("content_with_weight") or c.get("content"))
    ]

    if not chunks_text:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tài liệu chưa có chunk nội dung nào để xuất file Word.",
        )

    bio = chunks_to_docx(chunks_text, doc_title=filename)
    safe_filename = f"{base_name}_formatted.docx"
    encoded_filename = urllib.parse.quote(safe_filename)

    return StreamingResponse(
        bio,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f'attachment; filename="{encoded_filename}"; filename*=UTF-8\'\'{encoded_filename}',
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


@router.post("/parser/preview")
async def preview_document_chunks_api(
    file: UploadFile = File(...),
    _: str = Depends(verify_client_api_key),
):
    #//- bóc tách và xem trước kết quả cắt chunk độc lập theo chuẩn atomic
    filename = file.filename or "document"
    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tệp tải lên rỗng.",
        )

    parser = DocumentParser()
    try:
        parsed_md = await parser.parse_bytes(file_bytes, filename)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Lỗi bóc tách tài liệu: {str(e)}",
        )

    raw_chunks = parsed_md.split("### [")
    chunks = [("### [" + c).strip() for c in raw_chunks if c.strip()]

    return {
        "success": True,
        "filename": filename,
        "total_chunks": len(chunks),
        "total_chars": len(parsed_md),
        "chunks": chunks,
        "markdown": parsed_md,
    }


@router.post("/parser/export")
async def export_document_chunks_api(
    file: UploadFile = File(...),
    format: str = Query("docx", description="Định dạng xuất ('docx' hoặc 'md')"),
    _: str = Depends(verify_client_api_key),
):
    #//- bóc tách độc lập và xuất file word hoặc markdown có giữ nguyên tiền tố ###
    filename = file.filename or "document"
    base_name = os.path.splitext(filename)[0]
    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tệp tải lên rỗng.",
        )

    parser = DocumentParser()
    try:
        parsed_md = await parser.parse_bytes(file_bytes, filename)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Lỗi bóc tách tài liệu: {str(e)}",
        )

    raw_chunks = parsed_md.split("### [")
    chunks = [("### [" + c).strip() for c in raw_chunks if c.strip()]

    fmt = format.lower().strip()
    if fmt in ("md", "markdown"):
        bio = io.BytesIO(parsed_md.encode("utf-8"))
        safe_filename = f"{base_name}_chunked.md"
        encoded_filename = urllib.parse.quote(safe_filename)
        return StreamingResponse(
            bio,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{encoded_filename}"; filename*=UTF-8\'\'{encoded_filename}',
                "Access-Control-Expose-Headers": "Content-Disposition",
            },
        )
    else:
        #//- xuất ra word docx giữ nguyên dòng tiền tố ### ở đầu mỗi chunk
        bio = chunks_to_raw_hash_docx(chunks, doc_title=filename)
        safe_filename = f"{base_name}_chunked.docx"
        encoded_filename = urllib.parse.quote(safe_filename)
        return StreamingResponse(
            bio,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={
                "Content-Disposition": f'attachment; filename="{encoded_filename}"; filename*=UTF-8\'\'{encoded_filename}',
                "Access-Control-Expose-Headers": "Content-Disposition",
            },
        )


@router.post("/retrieval-test")
async def retrieval_test(
    req: RetrievalTestRequest,
    _: str = Depends(verify_client_api_key),
):
    #//- thử nghiệm tìm kiếm ngữ nghĩa theo từng dự án và chi nhánh
    norm_project = req.project_code.strip()
    norm_tenant = (req.tenant_id or "default").strip()

    #//- 1. lấy danh sách dataset_ids từ redis cache (hỗ trợ phân cấp chi nhánh + trụ sở)
    dataset_ids = get_dataset_ids_for_project(norm_project, norm_tenant)

    #//- 2. nếu redis chưa có, fallback tra cứu mysql và nạp bù vào redis
    if not dataset_ids:
        if norm_tenant != "default":
            branch_ds = get_dataset_by_tenant(norm_project, norm_tenant)
            if branch_ds:
                b_id = branch_ds["dataset_id"]
                dataset_ids.append(b_id)
                sync_dataset_to_redis(
                    norm_project,
                    norm_tenant,
                    b_id,
                    name=branch_ds.get("name") or "",
                    description=branch_ds.get("description") or "",
                )
        default_ds = get_dataset_by_tenant(norm_project, "default")
        if default_ds:
            d_id = default_ds["dataset_id"]
            if d_id not in dataset_ids:
                dataset_ids.append(d_id)
                sync_dataset_to_redis(
                    norm_project,
                    "default",
                    d_id,
                    name=default_ds.get("name") or "",
                    description=default_ds.get("description") or "",
                )

    #//- 3. nếu vẫn không có dataset nào thì thông báo rõ ràng
    if not dataset_ids:
        return {
            "success": False,
            "message": f"Chưa có Dataset nào được cấu hình cho dự án '{norm_project}', chi nhánh '{norm_tenant}'.",
            "project_code": norm_project,
            "tenant_id": norm_tenant,
            "dataset_ids": [],
            "data": {"chunks": [], "total": 0},
        }

    #//- 4. gọi ragflow retrieval api với hybrid search
    try:
        retrieval_res = await ragflow.retrieve(
            question=req.question,
            dataset_ids=dataset_ids,
            top_k=req.top_k,
            similarity_threshold=req.similarity_threshold,
            vector_similarity_weight=req.vector_similarity_weight,
        )
        return {
            "success": True,
            "project_code": norm_project,
            "tenant_id": norm_tenant,
            "dataset_ids": dataset_ids,
            "question": req.question,
            "data": retrieval_res,
        }
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Lỗi khi thực hiện tìm kiếm trên RAGFlow: {str(e)}",
        )



@router.delete("/datasets/{dataset_id}")
async def delete_dataset_api(
    dataset_id: str,
    _: str = Depends(verify_client_api_key),
):
    #//- lấy thông tin dataset trước khi xóa để gỡ bỏ khỏi redis cache
    ds_record = get_dataset_by_id(dataset_id)
    project_code = ds_record.get("project_code") if ds_record else None
    tenant_id = ds_record.get("tenant_id") if ds_record else None

    #//- xóa dataset trên ragflow
    try:
        await ragflow.delete_dataset([dataset_id])
    except Exception as e:
        pass

    #//- xóa cứng dataset và toàn bộ documents trực thuộc khỏi mysql
    deleted = delete_dataset_record(dataset_id)

    #//- gỡ bỏ dataset_id khỏi redis cache để đồng bộ ngay lập tức
    if project_code and tenant_id:
        remove_dataset_from_redis(project_code, tenant_id, dataset_id)

    return {
        "success": True,
        "dataset_id": dataset_id,
        "deleted": deleted,
        "message": f"Đã xóa hoàn toàn dataset '{dataset_id}' trên RAGFlow, cơ sở dữ liệu và cache.",
    }


@router.delete("/datasets/{dataset_id}/documents/{document_id}")
async def delete_document_api(
    dataset_id: str,
    document_id: str,
    _: str = Depends(verify_client_api_key),
):
    #//- xóa tài liệu trên ragflow và đồng bộ xóa khỏi mysql
    doc = get_document_by_id(document_id)
    rag_doc_id = doc.get("document_id") if doc else document_id

    try:
        await ragflow.delete_documents(dataset_id, [rag_doc_id])
    except Exception as e:
        pass

    deleted = delete_document_record(document_id)
    return {
        "success": True,
        "dataset_id": dataset_id,
        "document_id": document_id,
        "rag_doc_id": rag_doc_id,
        "deleted": deleted,
        "message": f"Đã xóa tài liệu '{document_id}' trên RAGFlow và cơ sở dữ liệu.",
    }


class CreateChunkRequest(BaseModel):
    content: str = Field(..., description="Nội dung văn bản của chunk cần thêm mới")


class UpdateChunkRequest(BaseModel):
    content: str = Field(..., description="Nội dung văn bản mới cập nhật cho chunk")


class DeleteChunksRequest(BaseModel):
    chunk_ids: List[str] = Field(..., description="Danh sách các chunk id cần xóa")


@router.get("/datasets/{dataset_id}/documents/{document_id}/chunks")
async def get_dataset_document_chunks_api(
    dataset_id: str,
    document_id: str,
    page: int = Query(1, ge=1, description="Số trang"),
    page_size: int = Query(30, ge=1, le=1000, description="Kích thước trang"),
    _: str = Depends(verify_client_api_key),
):
    #//- tra cứu chi tiết các khối cắt (chunks) theo dataset_id và document_id
    doc = get_document_by_id(document_id)
    rag_doc_id = doc.get("document_id") if doc else document_id
    chunk_data = await ragflow.get_document_chunks(
        dataset_id=dataset_id,
        document_id=rag_doc_id,
        page=page,
        page_size=page_size,
    )
    return {
        "success": True,
        "dataset_id": dataset_id,
        "document_id": document_id,
        "rag_doc_id": rag_doc_id,
        "data": chunk_data,
    }


@router.post("/datasets/{dataset_id}/documents/{document_id}/chunks")
async def create_chunk_api(
    dataset_id: str,
    document_id: str,
    req: CreateChunkRequest,
    _: str = Depends(verify_client_api_key),
):
    #//- tạo mới một chunk đơn lẻ trên ragflow thông qua knowledge gateway
    try:
        doc = get_document_by_id(document_id)
        rag_doc_id = doc.get("document_id") if doc else document_id
        chunk_data = await ragflow.create_chunk(
            dataset_id=dataset_id,
            document_id=rag_doc_id,
            content=req.content,
        )
        chunk_id = None
        if isinstance(chunk_data, dict):
            chunk_id = chunk_data.get("chunk", {}).get("id") or chunk_data.get("id")
        return {
            "success": True,
            "dataset_id": dataset_id,
            "document_id": document_id,
            "rag_doc_id": rag_doc_id,
            "chunk_id": chunk_id,
            "data": chunk_data,
        }
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi tạo chunk trên RAGFlow: {str(e)}",
        )


@router.put("/datasets/{dataset_id}/documents/{document_id}/chunks/{chunk_id}")
async def update_chunk_api(
    dataset_id: str,
    document_id: str,
    chunk_id: str,
    req: UpdateChunkRequest,
    _: str = Depends(verify_client_api_key),
):
    #//- cập nhật nội dung một chunk đơn lẻ trên ragflow
    try:
        doc = get_document_by_id(document_id)
        rag_doc_id = doc.get("document_id") if doc else document_id
        ok = await ragflow.update_chunk(
            dataset_id=dataset_id,
            document_id=rag_doc_id,
            chunk_id=chunk_id,
            content=req.content,
        )
        return {
            "success": ok,
            "dataset_id": dataset_id,
            "document_id": document_id,
            "rag_doc_id": rag_doc_id,
            "chunk_id": chunk_id,
            "message": "Đã cập nhật chunk trên RAGFlow thành công." if ok else "Cập nhật chunk thất bại.",
        }
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi cập nhật chunk trên RAGFlow: {str(e)}",
        )


@router.delete("/datasets/{dataset_id}/documents/{document_id}/chunks")
async def delete_chunks_api(
    dataset_id: str,
    document_id: str,
    req: DeleteChunksRequest,
    _: str = Depends(verify_client_api_key),
):
    #//- xóa danh sách các chunk đơn lẻ trên ragflow
    try:
        doc = get_document_by_id(document_id)
        rag_doc_id = doc.get("document_id") if doc else document_id
        ok = await ragflow.delete_chunks_by_ids(
            dataset_id=dataset_id,
            document_id=rag_doc_id,
            chunk_ids=req.chunk_ids,
        )
        return {
            "success": ok,
            "dataset_id": dataset_id,
            "document_id": document_id,
            "rag_doc_id": rag_doc_id,
            "deleted_count": len(req.chunk_ids),
            "message": f"Đã gửi lệnh xóa {len(req.chunk_ids)} chunk trên RAGFlow thành công.",
        }
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Lỗi xóa chunk trên RAGFlow: {str(e)}",
        )

