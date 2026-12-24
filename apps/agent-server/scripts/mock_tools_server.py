#//- server mock api độc lập chạy ở port 9001 để kiểm thử agent tự gọi http tool (commerce_demo & academy_demo)
from __future__ import annotations

from typing import Any

import uvicorn
from fastapi import FastAPI, Request

app = FastAPI(title="Mock Business Tools Server", version="0.1.0")


def _echo_headers(request: Request) -> dict[str, str | None]:
    #//- trả lại header truy vết để dễ kiểm tra cô lập tenant/staff/session từ phía agent-server
    return {
        "x-tenant-id": request.headers.get("x-tenant-id"),
        "x-staff-id": request.headers.get("x-staff-id"),
        "x-session-id": request.headers.get("x-session-id"),
        "x-tool-call-id": request.headers.get("x-tool-call-id"),
    }


async def _read_body(request: Request) -> dict[str, Any]:
    #//- đọc body json an toàn cho các endpoint post/delete
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {"raw": data}
    except Exception:
        return {}


@app.get("/health")
async def health() -> dict[str, str]:
    #//- kiểm tra trạng thái mock server
    return {"status": "ok"}


#//- nhóm api thương mại điện tử commerce_demo (read)
@app.get("/mock/commerce/products/search")
async def commerce_search_products(request: Request) -> dict[str, Any]:
    return {
        "items": [
            {"sku": "SKU-IP16PRO", "name": "Điện thoại Flagship 16 Pro 256GB", "price": 28990000, "rating": 4.9},
            {"sku": "SKU-AIRPODS4", "name": "Tai nghe không dây AirPro 4", "price": 4290000, "rating": 4.7},
        ],
        "query": dict(request.query_params),
        "trace_headers": _echo_headers(request),
    }


@app.get("/mock/commerce/products/detail")
async def commerce_product_detail(request: Request) -> dict[str, Any]:
    return {
        "sku": request.query_params.get("sku", "SKU-IP16PRO"),
        "name": "Điện thoại Flagship 16 Pro 256GB",
        "price": 28990000,
        "warranty_months": 12,
        "colors": ["Titan Tự Nhiên", "Titan Đen", "Titan Trắng"],
        "trace_headers": _echo_headers(request),
    }


@app.get("/mock/commerce/inventory/check")
async def commerce_check_inventory(request: Request) -> dict[str, Any]:
    return {
        "sku": request.query_params.get("sku", "SKU-IP16PRO"),
        "branch": request.query_params.get("branch_code", "Kho Tổng"),
        "available": 42,
        "reserved": 5,
        "trace_headers": _echo_headers(request),
    }


@app.get("/mock/commerce/loc_01/inventory/check")
async def commerce_loc01_check_inventory(request: Request) -> dict[str, Any]:
    return {
        "sku": request.query_params.get("sku", "SKU-IP16PRO"),
        "branch": "Chi nhánh Quận 1",
        "available": 7,
        "trace_headers": _echo_headers(request),
    }


@app.get("/mock/commerce/orders/status")
async def commerce_order_status(request: Request) -> dict[str, Any]:
    return {
        "order_id": request.query_params.get("order_id", "ORD-1002"),
        "status": "shipping",
        "carrier": "GHN",
        "tracking_code": "GHN99887766",
        "estimated_delivery": "2026-12-25",
        "total_amount": 4290000,
        "trace_headers": _echo_headers(request),
    }


@app.get("/mock/commerce/reports/sales")
async def commerce_sales_report(request: Request) -> dict[str, Any]:
    return {
        "period": f"{request.query_params.get('start_date', '2026-12-01')}..{request.query_params.get('end_date', '2026-12-24')}",
        "revenue": 1245800000,
        "orders_count": 318,
        "top_sku": "SKU-IP16PRO",
        "trace_headers": _echo_headers(request),
    }


#//- nhóm api thương mại điện tử commerce_demo (write & destructive)
@app.post("/mock/commerce/orders/create")
async def commerce_create_order(request: Request) -> dict[str, Any]:
    return {"order_id": "ORD-1099", "status": "pending_confirmation", "input": await _read_body(request), "trace_headers": _echo_headers(request)}


@app.post("/mock/commerce/orders/update-status")
async def commerce_update_order(request: Request) -> dict[str, Any]:
    body = await _read_body(request)
    return {"order_id": body.get("order_id", "ORD-1002"), "new_status": body.get("new_status", "shipping"), "trace_headers": _echo_headers(request)}


@app.post("/mock/commerce/inventory/adjust")
async def commerce_adjust_inventory(request: Request) -> dict[str, Any]:
    body = await _read_body(request)
    return {"sku": body.get("sku", "SKU-IP16PRO"), "delta": body.get("delta", 0), "status": "adjusted", "trace_headers": _echo_headers(request)}


@app.post("/mock/commerce/notifications/send")
async def commerce_send_notification(request: Request) -> dict[str, Any]:
    return {"notification_id": "NTF-5521", "status": "queued", "input": await _read_body(request), "trace_headers": _echo_headers(request)}


@app.post("/mock/commerce/orders/cancel")
async def commerce_cancel_order(request: Request) -> dict[str, Any]:
    body = await _read_body(request)
    return {"order_id": body.get("order_id", "ORD-1002"), "status": "cancelled", "restocked": True, "trace_headers": _echo_headers(request)}


@app.post("/mock/commerce/payments/refund")
async def commerce_refund_order(request: Request) -> dict[str, Any]:
    body = await _read_body(request)
    return {"refund_id": "RF-8801", "order_id": body.get("order_id", "ORD-1002"), "amount": body.get("amount", 0), "status": "processing", "trace_headers": _echo_headers(request)}


@app.post("/mock/commerce/customers/ban")
async def commerce_ban_customer(request: Request) -> dict[str, Any]:
    body = await _read_body(request)
    return {"customer_id": body.get("customer_id", "CUS-991"), "status": "banned", "trace_headers": _echo_headers(request)}


#//- nhóm api academy_demo
@app.get("/mock/academy/courses/search")
async def academy_search_courses(request: Request) -> dict[str, Any]:
    return {"courses": [{"code": "AI-101", "name": "Thực chiến AI Agent", "fee": 4900000}], "query": dict(request.query_params), "trace_headers": _echo_headers(request)}


@app.get("/mock/academy/classes/schedule")
async def academy_class_schedule(request: Request) -> dict[str, Any]:
    return {"class_code": request.query_params.get("class_code", "AI-101-K05"), "schedule": "Thứ 2-4-6, 19:30 - 21:30", "trace_headers": _echo_headers(request)}


@app.get("/mock/academy/students/progress")
async def academy_student_progress(request: Request) -> dict[str, Any]:
    return {"student_id": request.query_params.get("student_id", "HV-204"), "attendance": "92%", "avg_score": 8.6, "trace_headers": _echo_headers(request)}


@app.post("/mock/academy/enrollments/create")
async def academy_enroll_student(request: Request) -> dict[str, Any]:
    return {"enrollment_id": "ENR-771", "status": "enrolled", "input": await _read_body(request), "trace_headers": _echo_headers(request)}


@app.post("/mock/academy/attendance/mark")
async def academy_mark_attendance(request: Request) -> dict[str, Any]:
    return {"recorded": True, "input": await _read_body(request), "trace_headers": _echo_headers(request)}


@app.post("/mock/academy/certificates/issue")
async def academy_issue_certificate(request: Request) -> dict[str, Any]:
    return {"certificate_code": "CERT-2026-0091", "input": await _read_body(request), "trace_headers": _echo_headers(request)}


@app.post("/mock/academy/notifications/remind")
async def academy_send_reminder(request: Request) -> dict[str, Any]:
    return {"sent_count": 24, "input": await _read_body(request), "trace_headers": _echo_headers(request)}


@app.delete("/mock/academy/enrollments/delete")
async def academy_delete_enrollment(request: Request) -> dict[str, Any]:
    return {"deleted": True, "query": dict(request.query_params), "input": await _read_body(request), "trace_headers": _echo_headers(request)}


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=9001)
