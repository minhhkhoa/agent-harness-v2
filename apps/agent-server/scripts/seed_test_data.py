#//- script seed dữ liệu mẫu nhiều dự án, nhiều tenant, agent và tool đầy đủ vào redis để kiểm thử xuyên suốt
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

#//- thêm thư mục gốc agent-server vào sys.path khi chạy trực tiếp từ dòng lệnh
SERVER_ROOT = Path(__file__).resolve().parent.parent
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from redis.asyncio import Redis

from app.core.config import get_settings
from app.core.registry import RedisRegistry
from app.core.schemas import (
    AgentMetadata,
    GuardrailsPolicy,
    RagDatasetMetadata,
    RolePolicy,
    SyncPayload,
    ToolMetadata,
)


def _commerce_tools() -> list[ToolMetadata]:
    #//- bộ 12 http tool nghiệp vụ cho dự án thương mại điện tử commerce_demo (6 builtin do hệ thống tự kế thừa)
    base_url = "http://localhost:9001/mock/commerce"
    return [
        #//- nhóm 5 tool http read
        ToolMetadata(
            id="search_products",
            name="search_products",
            description="Tìm kiếm danh sách sản phẩm trong catalog theo tên, từ khóa, danh mục, thương hiệu hoặc khoảng giá (search product, tìm hàng).",
            input_schema={
                "type": "object",
                "properties": {
                    "keyword": {"type": "string"},
                    "category": {"type": "string"},
                    "min_price": {"type": "number"},
                    "max_price": {"type": "number"},
                    "limit": {"type": "integer", "default": 5},
                },
                "required": ["keyword"],
            },
            access_level="read",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/products/search",
            method="GET",
            metadata={
                "category": "catalog",
                "mock_response": {
                    "items": [
                        {"sku": "SKU-IP16PRO", "name": "Điện thoại Flagship 16 Pro 256GB", "price": 28990000, "rating": 4.9},
                        {"sku": "SKU-AIRPODS4", "name": "Tai nghe không dây AirPro 4", "price": 4290000, "rating": 4.7},
                    ]
                },
            },
        ),
        ToolMetadata(
            id="get_product_detail",
            name="get_product_detail",
            description="Xem thông tin chi tiết sản phẩm, thông số kỹ thuật, bảo hành, màu sắc và đánh giá khách hàng theo SKU.",
            input_schema={
                "type": "object",
                "properties": {"sku": {"type": "string", "description": "Mã SKU sản phẩm"}},
                "required": ["sku"],
            },
            access_level="read",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/products/detail",
            method="GET",
            metadata={
                "category": "catalog",
                "mock_response": {
                    "sku": "SKU-IP16PRO",
                    "name": "Điện thoại Flagship 16 Pro 256GB",
                    "price": 28990000,
                    "warranty_months": 12,
                    "colors": ["Titan Tự Nhiên", "Titan Đen", "Titan Trắng"],
                },
            },
        ),
        ToolMetadata(
            id="check_inventory",
            name="check_inventory",
            description="Kiểm tra số lượng tồn kho sản phẩm theo mã SKU và chi nhánh cửa hàng (stock, inventory, còn hàng không).",
            input_schema={
                "type": "object",
                "properties": {
                    "sku": {"type": "string", "description": "Mã SKU sản phẩm"},
                    "branch_code": {"type": "string", "description": "Mã kho hoặc chi nhánh"},
                },
                "required": ["sku"],
            },
            access_level="read",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/inventory/check",
            method="GET",
            metadata={
                "category": "inventory",
                "branch": "Kho Tổng",
                "mock_response": {"sku": "SKU-IP16PRO", "branch": "Kho Tổng", "available": 42, "reserved": 5},
            },
        ),
        ToolMetadata(
            id="get_order_status",
            name="get_order_status",
            description="Tra cứu trạng thái đơn hàng, mã vận đơn, đơn vị vận chuyển và thời gian giao dự kiến (order status, kiểm tra đơn).",
            input_schema={
                "type": "object",
                "properties": {"order_id": {"type": "string", "description": "Mã đơn hàng, ví dụ ORD-1002"}},
                "required": ["order_id"],
            },
            access_level="read",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/orders/status",
            method="GET",
            metadata={
                "category": "order",
                "mock_response": {
                    "order_id": "ORD-1002",
                    "status": "shipping",
                    "carrier": "GHN",
                    "tracking_code": "GHN99887766",
                    "estimated_delivery": "2026-12-25",
                    "total_amount": 4290000,
                },
            },
        ),
        ToolMetadata(
            id="get_sales_report",
            name="get_sales_report",
            description="Lấy báo cáo doanh thu, số lượng đơn hàng, lợi nhuận và top sản phẩm bán chạy theo khoảng ngày (sales report, doanh số).",
            input_schema={
                "type": "object",
                "properties": {
                    "start_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "end_date": {"type": "string", "description": "YYYY-MM-DD"},
                    "branch_code": {"type": "string"},
                },
                "required": ["start_date", "end_date"],
            },
            access_level="read",
            allowed_roles=["manager", "admin", "owner", "super_admin"],
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/reports/sales",
            method="GET",
            metadata={
                "category": "analytics",
                "mock_response": {
                    "period": "2026-12-01..2026-12-22",
                    "revenue": 1245800000,
                    "orders_count": 318,
                    "top_sku": "SKU-IP16PRO",
                },
            },
        ),
        #//- nhóm 4 tool http write
        ToolMetadata(
            id="create_order",
            name="create_order",
            description="Tạo đơn hàng mới cho khách hàng gồm danh sách SKU, số lượng, địa chỉ giao hàng và phương thức thanh toán.",
            input_schema={
                "type": "object",
                "properties": {
                    "customer_phone": {"type": "string"},
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"sku": {"type": "string"}, "qty": {"type": "integer"}},
                            "required": ["sku", "qty"],
                        },
                    },
                    "shipping_address": {"type": "string"},
                    "payment_method": {"type": "string", "enum": ["cod", "bank_transfer", "card"]},
                },
                "required": ["customer_phone", "items", "shipping_address"],
            },
            access_level="write",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/orders/create",
            method="POST",
            metadata={
                "category": "order",
                "mock_response": {"order_id": "ORD-1099", "status": "pending_confirmation", "total_amount": 28990000},
            },
        ),
        ToolMetadata(
            id="update_order_status",
            name="update_order_status",
            description="Cập nhật trạng thái xử lý đơn hàng như xác nhận, đang đóng gói, đang giao hoặc đã hoàn tất.",
            input_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "new_status": {"type": "string", "enum": ["confirmed", "packing", "shipping", "completed"]},
                    "note": {"type": "string"},
                },
                "required": ["order_id", "new_status"],
            },
            access_level="write",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/orders/update-status",
            method="POST",
            metadata={
                "category": "order",
                "mock_response": {"order_id": "ORD-1002", "previous_status": "packing", "new_status": "shipping"},
            },
        ),
        ToolMetadata(
            id="adjust_inventory",
            name="adjust_inventory",
            description="Nhập kho, xuất kho hoặc điều chỉnh số lượng tồn kho sản phẩm theo SKU và lý do kiểm kê.",
            input_schema={
                "type": "object",
                "properties": {
                    "sku": {"type": "string"},
                    "delta": {"type": "integer", "description": "Số lượng cộng (+) hoặc trừ (-)"},
                    "reason": {"type": "string"},
                },
                "required": ["sku", "delta", "reason"],
            },
            access_level="write",
            allowed_roles=["warehouse", "manager", "admin", "owner"],
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/inventory/adjust",
            method="POST",
            metadata={
                "category": "inventory",
                "mock_response": {"sku": "SKU-IP16PRO", "old_qty": 42, "new_qty": 52, "delta": 10},
            },
        ),
        ToolMetadata(
            id="send_customer_notification",
            name="send_customer_notification",
            description="Gửi thông báo chăm sóc khách hàng qua SMS, Zalo hoặc Email về đơn hàng và khuyến mãi.",
            input_schema={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "string"},
                    "channel": {"type": "string", "enum": ["sms", "zalo", "email"]},
                    "message": {"type": "string"},
                },
                "required": ["customer_id", "channel", "message"],
            },
            access_level="write",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/notifications/send",
            method="POST",
            metadata={
                "category": "crm",
                "mock_response": {"notification_id": "NTF-5521", "status": "queued", "channel": "zalo"},
            },
        ),
        #//- nhóm 3 tool http destructive / yêu cầu xác nhận hitl
        ToolMetadata(
            id="cancel_order",
            name="cancel_order",
            description="Hủy đơn hàng đã xác nhận và giải phóng tồn kho (cancel order, hủy đơn).",
            input_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["order_id", "reason"],
            },
            access_level="destructive",
            requires_hitl=True,
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/orders/cancel",
            method="POST",
            metadata={
                "category": "order",
                "mock_response": {"order_id": "ORD-1002", "status": "cancelled", "restocked": True},
            },
        ),
        ToolMetadata(
            id="refund_order",
            name="refund_order",
            description="Hoàn tiền giao dịch cho đơn hàng về tài khoản gốc của khách (refund, hoàn tiền).",
            input_schema={
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "amount": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["order_id", "amount", "reason"],
            },
            access_level="destructive",
            requires_hitl=True,
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/payments/refund",
            method="POST",
            metadata={
                "category": "finance",
                "mock_response": {"refund_id": "RF-8801", "order_id": "ORD-1002", "amount": 4290000, "status": "processing"},
            },
        ),
        ToolMetadata(
            id="ban_customer_account",
            name="ban_customer_account",
            description="Khóa vĩnh viễn tài khoản khách hàng do gian lận hoặc vi phạm chính sách hệ thống.",
            input_schema={
                "type": "object",
                "properties": {
                    "customer_id": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["customer_id", "reason"],
            },
            access_level="destructive",
            allowed_roles=["admin", "owner", "super_admin"],
            requires_hitl=True,
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/customers/ban",
            method="POST",
            metadata={
                "category": "security",
                "mock_response": {"customer_id": "CUS-991", "status": "banned"},
            },
        ),
    ]


def _build_commerce_payloads() -> list[SyncPayload]:
    #//- tạo payload sync cho dự án commerce_demo gồm default và 1 chi nhánh loc_01 để test cô lập tenant
    tools = _commerce_tools()
    public_tool_ids = [
        "search_products",
        "get_product_detail",
        "check_inventory",
        "get_order_status",
        "create_order",
        "cancel_order",
        "refund_order",
    ]
    ops_tool_ids = [
        "search_products",
        "get_product_detail",
        "check_inventory",
        "get_order_status",
        "get_sales_report",
        "create_order",
        "update_order_status",
        "adjust_inventory",
        "send_customer_notification",
        "cancel_order",
        "refund_order",
        "ban_customer_account",
    ]
    admin_tool_ids = [t.id for t in tools]

    agents = [
        AgentMetadata(
            id="cs_public_bot",
            name="Trợ lý CSKH & Tư vấn",
            description="Hỗ trợ khách hàng tìm sản phẩm, kiểm tra tồn kho, tra cứu đơn hàng và giải đáp chính sách đổi trả.",
            access_level="PUBLIC",
            system_prompt=(
                "Bạn là Trợ lý CSKH của cửa hàng thương mại điện tử mẫu. "
                "Trả lời ngắn gọn, lịch sự bằng tiếng Việt có dấu. "
                "Chỉ giải đáp dựa trên dữ liệu hệ thống và không tự ý thực hiện hành động hoàn tiền/hủy đơn khi chưa được xác nhận."
            ),
            tool_ids=public_tool_ids,
            rag_dataset_ids=["ds_commerce_policy"],
            metadata={"department": "customer_service", "tier": "public"},
        ),
        AgentMetadata(
            id="ops_staff_assistant",
            name="Trợ lý Vận hành & Kho",
            description="Hỗ trợ nhân viên xử lý đơn hàng, cập nhật tồn kho, gửi thông báo khách hàng và xem báo cáo (theo quyền).",
            access_level="INTERNAL",
            allowed_roles=["staff", "support", "warehouse", "manager", "admin", "owner"],
            system_prompt=(
                "Bạn là Trợ lý Vận hành nội bộ. "
                "Hỗ trợ kiểm tra tồn kho, cập nhật trạng thái đơn và điều chỉnh kho chính xác theo quy trình. "
                "Luôn nhắc lại mã SKU hoặc mã đơn trước khi đề xuất thao tác ghi dữ liệu."
            ),
            tool_ids=ops_tool_ids,
            rag_dataset_ids=["ds_commerce_policy", "ds_commerce_sop"],
            metadata={"department": "operations", "tier": "internal"},
        ),
        AgentMetadata(
            id="admin_exec_agent",
            name="Trợ lý Quản trị Điều hành",
            description="Agent quyền cao nhất cho quản trị viên: toàn quyền xem báo cáo, hủy đơn, hoàn tiền và khóa tài khoản.",
            access_level="ADMIN",
            allowed_roles=["admin", "owner", "super_admin"],
            system_prompt=(
                "Bạn là Trợ lý Điều hành cấp cao dành riêng cho quản trị viên. "
                "Ưu tiên số liệu rõ ràng, ngắn gọn, luôn cảnh báo các thao tác nhạy cảm có requires_hitl trước khi thực thi."
            ),
            tool_ids=admin_tool_ids,
            rag_dataset_ids=["ds_commerce_policy", "ds_commerce_sop"],
            metadata={"department": "executive", "tier": "admin"},
        ),
    ]

    role_policy = RolePolicy(
        admin_roles=["admin", "owner", "super_admin"],
        internal_roles=["staff", "support", "warehouse", "manager"],
        role_agent_map={},
        role_tool_access={
            "guest": ["read"],
            "customer": ["read"],
            "staff": ["read", "write"],
            "support": ["read", "write"],
            "warehouse": ["read", "write"],
            "manager": ["read", "write"],
            "admin": ["read", "write", "destructive"],
            "owner": ["read", "write", "destructive"],
            "super_admin": ["read", "write", "destructive"],
        },
        metadata={"note": "cấu hình rbac chuẩn cho commerce_demo"},
    )

    guardrails_policy = GuardrailsPolicy(
        injection_enabled=True,
        injection_threshold=0.7,
        pii_enabled=True,
        pii_types=["phone", "email", "cccd", "credit_card"],
        pii_ttl_seconds=300,
        output_unmask_mode="partial",
        block_secret_leak=True,
    )

    rag_datasets = [
        RagDatasetMetadata(
            id="ds_commerce_policy",
            name="Chính sách đổi trả & bảo hành",
            description="Tài liệu chính sách đổi trả 30 ngày, bảo hành 12 tháng, biểu phí vận chuyển.",
        ),
        RagDatasetMetadata(
            id="ds_commerce_sop",
            name="Quy trình vận hành kho & hoàn tiền",
            description="SOP nội bộ cho nhân viên kho và bộ phận CSKH.",
        ),
    ]

    default_payload = SyncPayload(
        project_code="commerce_demo",
        tenant_id="default",
        agents=agents,
        tools=tools,
        rag_datasets=rag_datasets,
        role_policy=role_policy,
        guardrails_policy=guardrails_policy,
    )

    #//- dữ liệu riêng của chi nhánh loc_01 để kiểm thử cô lập tenant
    loc01_payload = SyncPayload(
        project_code="commerce_demo",
        tenant_id="loc_01",
        agents=[
            AgentMetadata(
                id="loc01_promo_bot",
                name="Trợ lý Chi nhánh Quận 1",
                description="Agent riêng của chi nhánh Quận 1, tư vấn ưu đãi tại quầy và kiểm tra tồn kho Quận 1.",
                tenant_id="loc_01",
                access_level="PUBLIC",
                system_prompt="Bạn là trợ lý riêng của Chi nhánh Quận 1. Luôn ưu tiên kiểm tra tồn kho tại Quận 1.",
                tool_ids=["search_products", "check_inventory"],
                metadata={"branch": "Chi nhánh Quận 1 - HCM"},
            )
        ],
        tools=[
            ToolMetadata(
                id="check_inventory",
                name="check_inventory",
                description="Kiểm tra tồn kho sản phẩm riêng tại Chi nhánh Quận 1 - TP.HCM theo SKU.",
                tenant_id="loc_01",
                input_schema={
                    "type": "object",
                    "properties": {"sku": {"type": "string"}},
                    "required": ["sku"],
                },
                access_level="read",
                source="http",
                execution_mode="proxy",
                endpoint="http://localhost:9001/mock/commerce/loc_01/inventory/check",
                method="GET",
                metadata={
                    "branch": "Chi nhánh Quận 1 - HCM",
                    "mock_response": {"sku": "SKU-IP16PRO", "branch": "Chi nhánh Quận 1", "available": 7},
                },
            )
        ],
    )

    return [default_payload, loc01_payload]


def _build_academy_payloads() -> list[SyncPayload]:
    #//- dữ liệu dự án thứ hai academy_demo (edtech, 8 http tool nghiệp vụ) để kiểm thử cô lập multi-project
    base_url = "http://localhost:9001/mock/academy"
    tools = [
        ToolMetadata(
            id="search_courses",
            name="search_courses",
            description="Tìm kiếm khóa học theo chủ đề, trình độ, học phí và hình thức học online/offline.",
            input_schema={"type": "object", "properties": {"keyword": {"type": "string"}, "level": {"type": "string"}}, "required": ["keyword"]},
            access_level="read",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/courses/search",
            method="GET",
            metadata={"mock_response": {"courses": [{"code": "AI-101", "name": "Thực chiến AI Agent", "fee": 4900000}]}},
        ),
        ToolMetadata(
            id="get_class_schedule",
            name="get_class_schedule",
            description="Xem lịch học, phòng học, giảng viên và ngày khai giảng theo mã lớp.",
            input_schema={"type": "object", "properties": {"class_code": {"type": "string"}}, "required": ["class_code"]},
            access_level="read",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/classes/schedule",
            method="GET",
            metadata={"mock_response": {"class_code": "AI-101-K05", "schedule": "Thứ 2-4-6, 19:30 - 21:30"}},
        ),
        ToolMetadata(
            id="get_student_progress",
            name="get_student_progress",
            description="Tra cứu tiến độ học tập, điểm bài tập và tỷ lệ chuyên cần của học viên.",
            input_schema={"type": "object", "properties": {"student_id": {"type": "string"}}, "required": ["student_id"]},
            access_level="read",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/students/progress",
            method="GET",
            metadata={"mock_response": {"student_id": "HV-204", "attendance": "92%", "avg_score": 8.6}},
        ),
        ToolMetadata(
            id="enroll_student",
            name="enroll_student",
            description="Ghi danh học viên mới vào lớp học và tạo mã phiếu thu học phí.",
            input_schema={
                "type": "object",
                "properties": {"student_name": {"type": "string"}, "phone": {"type": "string"}, "class_code": {"type": "string"}},
                "required": ["student_name", "phone", "class_code"],
            },
            access_level="write",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/enrollments/create",
            method="POST",
            metadata={"mock_response": {"enrollment_id": "ENR-771", "status": "enrolled"}},
        ),
        ToolMetadata(
            id="mark_attendance",
            name="mark_attendance",
            description="Điểm danh có mặt/vắng/đi muộn cho học viên trong buổi học.",
            input_schema={
                "type": "object",
                "properties": {"class_code": {"type": "string"}, "student_id": {"type": "string"}, "status": {"type": "string"}},
                "required": ["class_code", "student_id", "status"],
            },
            access_level="write",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/attendance/mark",
            method="POST",
            metadata={"mock_response": {"recorded": True, "status": "present"}},
        ),
        ToolMetadata(
            id="issue_certificate",
            name="issue_certificate",
            description="Cấp chứng chỉ hoàn thành khóa học cho học viên đạt điều kiện tốt nghiệp.",
            input_schema={"type": "object", "properties": {"student_id": {"type": "string"}, "course_code": {"type": "string"}}, "required": ["student_id", "course_code"]},
            access_level="write",
            allowed_roles=["academic_staff", "admin", "director"],
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/certificates/issue",
            method="POST",
            metadata={"mock_response": {"certificate_code": "CERT-2026-0091"}},
        ),
        ToolMetadata(
            id="send_class_reminder",
            name="send_class_reminder",
            description="Gửi thông báo nhắc lịch học, bài tập hoặc thay đổi phòng học cho cả lớp.",
            input_schema={"type": "object", "properties": {"class_code": {"type": "string"}, "message": {"type": "string"}}, "required": ["class_code", "message"]},
            access_level="write",
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/notifications/remind",
            method="POST",
            metadata={"mock_response": {"sent_count": 24}},
        ),
        ToolMetadata(
            id="delete_enrollment",
            name="delete_enrollment",
            description="Xóa hồ sơ ghi danh học viên khỏi lớp và hủy phiếu thu liên quan.",
            input_schema={"type": "object", "properties": {"enrollment_id": {"type": "string"}, "reason": {"type": "string"}}, "required": ["enrollment_id", "reason"]},
            access_level="destructive",
            requires_hitl=True,
            source="http",
            execution_mode="proxy",
            endpoint=f"{base_url}/enrollments/delete",
            method="DELETE",
            metadata={"mock_response": {"deleted": True, "enrollment_id": "ENR-771"}},
        ),
    ]

    agents = [
        AgentMetadata(
            id="student_advisor",
            name="Tư vấn viên Tuyển sinh",
            description="Hỗ trợ học viên tìm khóa học, xem lịch khai giảng và tính học phí ưu đãi.",
            access_level="PUBLIC",
            system_prompt="Bạn là tư vấn viên tuyển sinh của trung tâm đào tạo mẫu. Tư vấn ngắn gọn, thân thiện, đúng thông tin khóa học.",
            tool_ids=["search_courses", "get_class_schedule", "enroll_student", "delete_enrollment"],
            rag_dataset_ids=["ds_academy_catalog"],
        ),
        AgentMetadata(
            id="academic_manager",
            name="Trợ lý Học vụ & Quản lý lớp",
            description="Hỗ trợ giảng viên và học vụ điểm danh, theo dõi tiến độ, cấp chứng chỉ và xóa ghi danh.",
            access_level="INTERNAL",
            allowed_roles=["teacher", "academic_staff", "admin", "director"],
            system_prompt="Bạn là trợ lý học vụ nội bộ. Hỗ trợ quản lý lớp học, điểm danh và nhắc lịch học chính xác.",
            tool_ids=[t.id for t in tools],
            rag_dataset_ids=["ds_academy_catalog"],
        ),
    ]

    role_policy = RolePolicy(
        admin_roles=["admin", "director"],
        internal_roles=["teacher", "academic_staff"],
        role_tool_access={
            "guest": ["read"],
            "student": ["read"],
            "teacher": ["read", "write"],
            "academic_staff": ["read", "write"],
            "admin": ["read", "write", "destructive"],
            "director": ["read", "write", "destructive"],
        },
    )

    return [
        SyncPayload(
            project_code="academy_demo",
            tenant_id="default",
            agents=agents,
            tools=tools,
            rag_datasets=[
                RagDatasetMetadata(
                    id="ds_academy_catalog",
                    name="Danh mục khóa học & học phí 2026",
                    description="Thông tin chi tiết các khóa học, lộ trình và chính sách bảo lưu.",
                )
            ],
            role_policy=role_policy,
            guardrails_policy=GuardrailsPolicy(),
        )
    ]


def collect_payloads(project_filter: str | None = None) -> list[SyncPayload]:
    #//- gom toàn bộ payload seed theo filter dự án
    all_payloads: list[SyncPayload] = [
        *_build_commerce_payloads(),
        *_build_academy_payloads(),
    ]
    if not project_filter:
        return all_payloads
    target = project_filter.strip()
    return [p for p in all_payloads if p.project_code == target]


def print_summary(payloads: list[SyncPayload]) -> None:
    #//- in tóm tắt dữ liệu sẽ seed ra màn hình để kiểm tra nhanh
    print(f"Tong so goi sync: {len(payloads)}")
    for p in payloads:
        print(
            f"  - project={p.project_code} | tenant={p.tenant_id} | "
            f"agents={len(p.agents)} ({', '.join(a.id for a in p.agents)}) | "
            f"tools={len(p.tools)} | role_policy={'yes' if p.role_policy else 'no'}"
        )


async def seed_via_redis(payloads: list[SyncPayload], redis_url: str) -> None:
    #//- nạp trực tiếp các payload vào redis qua RedisRegistry
    redis_client = Redis.from_url(redis_url, decode_responses=True)
    try:
        registry = RedisRegistry(redis_client)
        for p in payloads:
            res = await registry.sync(p)
            print(
                f"[OK redis] project={res.project_code} tenant={res.tenant_id} "
                f"agents={res.upserted_agents} tools={res.upserted_tools} "
                f"rag={res.updated_rag_datasets} role_policy={res.updated_role_policy}"
            )
    finally:
        await redis_client.aclose()


async def seed_via_api(payloads: list[SyncPayload], base_url: str, api_key: str) -> None:
    #//- nạp qua api POST /api/agent/sync để đi qua đúng lớp bảo vệ http
    import httpx

    url = f"{base_url.rstrip('/')}/api/agent/sync"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=20.0) as client:
        for p in payloads:
            resp = await client.post(url, headers=headers, json=p.model_dump(mode="json"))
            resp.raise_for_status()
            data: dict[str, Any] = resp.json()
            print(
                f"[OK api] project={data['project_code']} tenant={data['tenant_id']} "
                f"agents={data['upserted_agents']} tools={data['upserted_tools']} "
                f"rag={data['updated_rag_datasets']} role_policy={data['updated_role_policy']}"
            )


def main() -> None:
    #//- parse tham số dòng lệnh và thực thi seed dữ liệu mẫu
    parser = argparse.ArgumentParser(description="Seed dữ liệu mẫu nhiều project/agent/tool vào Redis.")
    parser.add_argument("--project", default=None, help="Chỉ seed 1 project (commerce_demo hoặc academy_demo)")
    parser.add_argument("--mode", choices=["redis", "api"], default="redis", help="Nạp trực tiếp Redis hoặc qua HTTP API")
    parser.add_argument("--base-url", default="http://localhost:8000", help="URL agent-server khi dùng --mode api")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ in tóm tắt dữ liệu, không ghi Redis")
    args = parser.parse_args()

    payloads = collect_payloads(args.project)
    if not payloads:
        print(f"Khong tim thay project phu hop: {args.project}")
        raise SystemExit(1)

    print_summary(payloads)
    if args.dry_run:
        print("[DRY-RUN] Khong ghi du lieu vao Redis.")
        return

    settings = get_settings()
    if args.mode == "redis":
        redis_url = settings.require_redis_url()
        asyncio.run(seed_via_redis(payloads, redis_url))
    else:
        api_key = settings.require_api_key()
        asyncio.run(seed_via_api(payloads, args.base_url, api_key))


if __name__ == "__main__":
    main()
