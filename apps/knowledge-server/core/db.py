import uuid
import pymysql
from contextlib import contextmanager
from typing import Optional, List, Dict, Any
from loguru import logger
from core.config import settings

@contextmanager
def get_db_connection():
    #//- context manager kết nối mysql qua pymysql
    conn = pymysql.connect(
        host=settings.MYSQL_HOST,
        port=settings.MYSQL_PORT,
        user=settings.MYSQL_USER,
        password=settings.MYSQL_PASSWORD,
        database=settings.MYSQL_DATABASE,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
    )
    try:
        yield conn
    finally:
        conn.close()


def get_dataset_by_tenant(project_code: str, tenant_id: str = "default") -> Optional[Dict[str, Any]]:
    #//- lấy thông tin dataset mặc định theo dự án và khách thuê
    norm_tenant = (tenant_id or "default").strip()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            sql = "SELECT * FROM `ai_rag_dataset` WHERE `project_code` = %s AND `tenant_id` = %s LIMIT 1"
            cur.execute(sql, (project_code, norm_tenant))
            return cur.fetchone()


def get_dataset_by_tenant_and_name(project_code: str, tenant_id: str, name: str) -> Optional[Dict[str, Any]]:
    #//- lấy thông tin dataset chính xác theo dự án, khách thuê và tên kho tri thức
    norm_tenant = (tenant_id or "default").strip()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            sql = "SELECT * FROM `ai_rag_dataset` WHERE `project_code` = %s AND `tenant_id` = %s AND `name` = %s LIMIT 1"
            cur.execute(sql, (project_code, norm_tenant, name.strip()))
            return cur.fetchone()


def get_dataset_by_id(dataset_id: str) -> Optional[Dict[str, Any]]:
    #//- lấy thông tin dataset theo dataset_id trên ragflow
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            sql = "SELECT * FROM `ai_rag_dataset` WHERE `dataset_id` = %s LIMIT 1"
            cur.execute(sql, (dataset_id.strip(),))
            return cur.fetchone()


def list_datasets_for_tenant(project_code: str, tenant_id: str = "default") -> List[Dict[str, Any]]:
    #//- lấy danh sách toàn bộ các dataset thuộc dự án và khách thuê
    norm_tenant = (tenant_id or "default").strip()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            sql = "SELECT * FROM `ai_rag_dataset` WHERE `project_code` = %s AND `tenant_id` = %s ORDER BY `created_at` DESC"
            cur.execute(sql, (project_code, norm_tenant))
            return cur.fetchall()


def create_dataset_record(
    project_code: str,
    tenant_id: str,
    dataset_id: str,
    name: str,
    description: Optional[str] = None,
    avatar: Optional[str] = None,
) -> str:
    #//- tạo mới bản ghi dataset trong mysql shadow database
    record_id = str(uuid.uuid4())
    norm_tenant = (tenant_id or "default").strip()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            sql = """
            INSERT INTO `ai_rag_dataset` (`id`, `project_code`, `tenant_id`, `dataset_id`, `name`, `description`, `avatar`)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE `name` = VALUES(`name`), `description` = VALUES(`description`)
            """
            cur.execute(sql, (record_id, project_code, norm_tenant, dataset_id, name, description, avatar))
    return record_id


def create_document_record(
    dataset_id: str,
    document_id: str,
    name: str,
    size: int,
    doc_type: str,
    chunk_method: str = "delimiter",
    status: str = "PENDING",
) -> str:
    #//- tạo mới bản ghi theo dõi tài liệu
    record_id = str(uuid.uuid4())
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            sql = """
            INSERT INTO `ai_rag_knowledge_document`
            (`id`, `dataset_id`, `document_id`, `name`, `size`, `type`, `chunk_method`, `status`, `progress`)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0.0)
            """
            cur.execute(sql, (record_id, dataset_id, document_id, name, size, doc_type, chunk_method, status))
    return record_id


def update_document_progress(
    id_or_doc_id: str,
    status: str,
    progress: float = 0.0,
    chunk_count: int = 0,
    token_count: int = 0,
    error_msg: Optional[str] = None,
) -> bool:
    #//- cập nhật tiến độ và trạng thái xử lý tài liệu
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            sql = """
            UPDATE `ai_rag_knowledge_document`
            SET `status` = %s, `progress` = %s, `chunk_count` = %s, `token_count` = %s, `error_msg` = %s
            WHERE `id` = %s OR `document_id` = %s
            """
            affected = cur.execute(sql, (status, progress, chunk_count, token_count, error_msg, id_or_doc_id, id_or_doc_id))
            return affected > 0


def update_document_rag_id(record_id: str, ragflow_doc_id: str) -> bool:
    #//- cập nhật mã định danh tài liệu thực tế trả về từ ragflow
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            sql = "UPDATE `ai_rag_knowledge_document` SET `document_id` = %s WHERE `id` = %s"
            return cur.execute(sql, (ragflow_doc_id, record_id)) > 0


def get_document_by_id(id_or_doc_id: str) -> Optional[Dict[str, Any]]:
    #//- lấy thông tin tài liệu theo id bản ghi hoặc id tài liệu ragflow
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            sql = "SELECT * FROM `ai_rag_knowledge_document` WHERE `id` = %s OR `document_id` = %s LIMIT 1"
            cur.execute(sql, (id_or_doc_id, id_or_doc_id))
            return cur.fetchone()


def list_documents_by_tenant(project_code: str, tenant_id: str = "default") -> List[Dict[str, Any]]:
    #//- lấy danh sách tài liệu thuộc tenant cụ thể thông qua join bảng dataset
    norm_tenant = (tenant_id or "default").strip()
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            sql = """
            SELECT d.*, s.project_code, s.tenant_id, s.name as dataset_name
            FROM `ai_rag_knowledge_document` d
            JOIN `ai_rag_dataset` s ON d.dataset_id = s.dataset_id
            WHERE s.project_code = %s AND s.tenant_id = %s
            ORDER BY d.created_at DESC
            """
            cur.execute(sql, (project_code, norm_tenant))
            return cur.fetchall()


def delete_document_record(id_or_doc_id: str) -> bool:
    #//- xóa bản ghi tài liệu khỏi cơ sở dữ liệu mysql
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            sql = "DELETE FROM `ai_rag_knowledge_document` WHERE `id` = %s OR `document_id` = %s"
            return cur.execute(sql, (id_or_doc_id, id_or_doc_id)) > 0


def delete_dataset_record(dataset_id: str) -> bool:
    #//- xóa bản ghi dataset và toàn bộ tài liệu trực thuộc khỏi mysql
    with get_db_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM `ai_rag_knowledge_document` WHERE `dataset_id` = %s", (dataset_id,))
            affected = cur.execute("DELETE FROM `ai_rag_dataset` WHERE `dataset_id` = %s", (dataset_id,))
            return affected > 0
