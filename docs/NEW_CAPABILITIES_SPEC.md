# Đặc Tả Các Tính Năng Mới Của v2 (`NEW_CAPABILITIES_SPEC.md`)

> Tài liệu này khóa thiết kế tối thiểu cho các năng lực **chưa có ở `agent_brain` cũ** để AI coding triển khai gọn, đúng trọng tâm, không vẽ thừa.

---

## 1. Eval Suite (`evals/` — Slice 6)
- **Đầu vào:** file JSONL (có thể xuất thẳng từ `GET /api/agent/feedback/export`).
- **Mỗi dòng test case gồm:**
  ```json
  {
    "id": "case_001",
    "project_code": "demo",
    "tenant_id": "default",
    "query": "...",
    "expected_intent": "KNOWLEDGE",
    "expected_tools": ["search_rag"],
    "expected_agent": "supervisor",
    "expected_answer": "..."
  }
  ```
- **Chỉ số bắt buộc:** Routing Accuracy, Routing Latency (ms), Tool Precision/Recall, Trajectory Hop Count, Final Answer Score (LLM-as-a-Judge).

## 2. MCP Client Adapter (`app/tools/mcp_client/` — Slice 4)
- Hỗ trợ transport: `stdio`, `SSE`, `Streamable HTTP`.
- Tự discover tool từ MCP Server và bọc thành `ToolContract(source="mcp")`.
- Bắt buộc gắn phạm vi `(project_code, tenant_id)` cho từng kết nối MCP — cấm chia sẻ session MCP có quyền riêng giữa các tenant.

## 3. Structured Handoff Contract (`app/runtime/handoff.py` — Slice 7)
- Thay chuỗi text tự do khi Supervisor giao việc cho Worker bằng JSON schema:
  ```json
  {
    "goal": "mục tiêu cụ thể trong 1 câu",
    "relevant_facts": ["thông tin đã biết cần thiết"],
    "constraints": ["giới hạn nghiệp vụ/quyền hạn"],
    "allowed_tools": ["tên tool được phép dùng"]
  }
  ```
- Worker chạy trong **context cô lập** (chỉ nhận handoff payload + dữ liệu liên quan, không nhận cả lịch sử dài gây nhiễu).
- Vẫn bắt buộc chạy `validate_handoff` kiểm tra RBAC trước khi chuyển giao.

## 4. HITL (`interrupt` / `resume` — Slice 7)
- Tool nào có `access_level == "destructive"` hoặc `requires_hitl == True`:
  1. Graph tạm dừng bằng `interrupt()` của LangGraph.
  2. Trả trạng thái `pending_approval` kèm `tool_name`, `sanitized_args`, `reason`, `checkpoint_id`.
  3. Client gọi `POST /api/agent/resume` với `approve` mới thực thi thật, `reject` thì hủy và trả phản hồi lịch sự.

## 5. Guardrails 4 Tầng & Audit Log (Slice 9)
1. **Input Guard:** `normalize_for_guard` → kiểm tra Prompt Injection & Domain Scope.
2. **PII Vault:** mã hóa PII trước khi gửi LLM (có Luhn check cho thẻ); unmask ở đầu ra theo `full` / `partial` / `keep_masked`.
3. **Tool Arg Guard:** validate schema & phát hiện payload bất thường trước khi execute tool.
4. **Output Guard:** chống leak secret/system prompt cho cả sync lẫn `StreamingOutputGuardBuffer` (SSE).
- **Audit Log:** ghi sự kiện chặn `{trace_id, project_code, tenant_id, stage, rule, action, timestamp}` — **cấm lưu raw secret/PII**.

## 6. Plugin Manifest (`app/plugins/` — Slice 10)
```yaml
id: crm_basic
version: 1.0.0
description: "Gói năng lực CRM cơ bản"
tools:
  - type: http # hoặc mcp / local
    ref: crm_tools.yaml
prompts:
  - skills/crm_skill.jinja2
guardrails:
  pii_types: ["phone", "email"]
permissions:
  default_access_level: INTERNAL
```
- Bật/tắt theo `(project_code, tenant_id)` qua Redis mà không sửa code lõi.

## 7. Long-Term Memory (`app/memory/long_term/` — Slice 10)
- Khóa cô lập bắt buộc: `(project_code, tenant_id, user_id)`.
- Hai loại lưu trữ:
  - **Semantic:** thông tin bền vững về user (tên, sở thích, lưu ý).
  - **Episodic:** tóm tắt ngắn các tương tác/sự cố đáng nhớ.
- Bắt buộc có API `DELETE /api/agent/memory/{user_id}` để xóa sạch dữ liệu khi được yêu cầu.

## 8. Circuit Breaker & Rate Limit (Slice 4)
- Theo từng `tool_id` + `tenant_id`: nếu lỗi liên tiếp vượt ngưỡng (vd 5 lần trong 30s) → mở mạch tạm thời (fail-fast) để không spam hệ thống đối tác.
