import os
from typing import Optional
from fastapi import (
    APIRouter,
    UploadFile,
    File,
    Form,
    Depends,
    HTTPException,
    BackgroundTasks,
    status,
)
from loguru import logger

from core.security import verify_client_api_key
from core.db import (
    get_dataset_by_tenant,
    get_dataset_by_tenant_and_name,
    create_dataset_record,
    create_document_record,
)
from core.redis_client import sync_dataset_to_redis
from parsers.document_parser import DocumentParser
from ragflow.client import RAGFlowClient
from services.knowledge_service import KnowledgeService

router = APIRouter()
parser = DocumentParser()
ragflow = RAGFlowClient()
knowledge_service = KnowledgeService()


@router.post("/upload", status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    project_code: str = Form(...),
    tenant_id: str = Form("default"),
    dataset_name: Optional[str] = Form(None),
    _: str = Depends(verify_client_api_key),
):
    #//- kiểm tra định dạng file
    filename = file.filename or "unknown.txt"
    if not parser.is_supported(filename):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Định dạng file '{filename}' không được hỗ trợ. Vui lòng tải lên file: .pdf, .docx, .xlsx, .pptx, .csv, .txt, .md",
        )

    #//- đọc dữ liệu file nhị phân
    file_bytes = await file.read()
    file_size = len(file_bytes)
    if file_size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File rỗng, vui lòng kiểm tra lại nội dung.",
        )

    norm_tenant = (tenant_id or "default").strip()
    norm_project = project_code.strip()

    #//- chuẩn hóa tên dataset đảm bảo luôn có tiền tố project_code và tenant_id
    clean_ds_name = (dataset_name or "").strip()
    if clean_ds_name:
        clean_ds_name = clean_ds_name.removeprefix(norm_project).strip("_")
        clean_ds_name = clean_ds_name.removeprefix(norm_tenant).strip("_")
        ds_title = (
            f"{norm_project}_{norm_tenant}_{clean_ds_name}"
            if clean_ds_name
            else f"ds_{norm_project}_{norm_tenant}"
        )
    else:
        #//- fallback an toàn nếu client không truyền dataset_name tránh vỡ logic
        ds_title = f"ds_{norm_project}_{norm_tenant}"

    #//- tìm dataset chính xác theo tên ds_title thuộc tenant để hỗ trợ đa kho tri thức riêng biệt
    ds_record = get_dataset_by_tenant_and_name(norm_project, norm_tenant, ds_title)
    if not ds_record:
        try:
            rag_ds_id = await ragflow.get_or_create_dataset(ds_title, delimiter="`###`")
            create_dataset_record(
                project_code=norm_project,
                tenant_id=norm_tenant,
                dataset_id=rag_ds_id,
                name=ds_title,
                description=f"Dataset cho dự án {norm_project}, chi nhánh {norm_tenant}, kho {ds_title}",
            )
            sync_dataset_to_redis(
                norm_project,
                norm_tenant,
                rag_ds_id,
                name=ds_title,
                description=f"Dataset cho dự án {norm_project}, chi nhánh {norm_tenant}, kho {ds_title}",
            )
        except Exception as e:
            logger.error(f"[UPLOAD] Lỗi khởi tạo dataset trên RAGFlow: {e}")
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Không thể khởi tạo Dataset trên RAGFlow: {str(e)}",
            )
    else:
        rag_ds_id = ds_record["dataset_id"]
        #//- đồng bộ lại vào redis cache phòng trường hợp redis bị restart hoặc mất cache
        sync_dataset_to_redis(
            norm_project,
            norm_tenant,
            rag_ds_id,
            name=ds_record.get("name") or ds_title,
            description=ds_record.get("description") or "",
        )

    #//- tạo tên hiển thị cho file với tiền tố nhận diện dự án và cơ sở/chi nhánh
    display_filename = f"{norm_project}_{norm_tenant}_{filename}"

    #//- tạo bản ghi document trong mysql ở trạng thái pending
    ext = os.path.splitext(filename)[1].lstrip(".").lower()
    temp_doc_id = f"pending_{os.urandom(8).hex()}"
    record_id = create_document_record(
        dataset_id=rag_ds_id,
        document_id=temp_doc_id,
        name=display_filename,
        size=file_size,
        doc_type=ext,
        chunk_method="delimiter",
        status="PENDING",
    )

    #//- đẩy tác vụ xử lý bóc tách ngầm vào background tasks với tên hiển thị đầy đủ
    background_tasks.add_task(
        knowledge_service.ingest_document_background,
        record_id=record_id,
        dataset_id=rag_ds_id,
        filename=display_filename,
        file_bytes=file_bytes,
    )

    return {
        "success": True,
        "document_id": record_id,
        "dataset_id": rag_ds_id,
        "project_code": norm_project,
        "tenant_id": norm_tenant,
        "filename": display_filename,
        "original_filename": filename,
        "size": file_size,
        "status": "PENDING",
        "message": "File đã được tiếp nhận và đang xử lý bóc tách ngầm.",
    }
