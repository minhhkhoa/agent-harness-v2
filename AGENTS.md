# AGENTS.md — Quy Tắc Bắt Buộc Cho AI Coding (`agent-harness-v2`)

> Mọi trợ lý AI (Antigravity, Cursor, Windsurf, Copilot, Claude Code...) **BẮT BUỘC** đọc và tuân thủ file này trước khi viết hoặc sửa code trong repo `agent-harness-v2`.

---

## 1. Nguyên Tắc Kiến Trúc Cốt Lõi

1. **100% Generic & Metadata-Driven (Cấm Hardcode):**
   - CẤM hardcode tên miền nghiệp vụ cụ thể (vd: `nail`, `salon`, `spa`, `clinic`, `hotel`...) vào code lõi.
   - Mọi Agent, Prompt, Tool Schema, Endpoint, RBAC Policy, Guardrails Policy và Plugin đều nạp động qua metadata (Redis / API `/api/agent/sync` / Plugin Manifest).
2. **Cô Lập Multi-Project & Multi-Tenant Tuyệt Đối:**
   - Mọi thao tác dữ liệu (Agent, Tool, Checkpointer, Long-term Memory, Usage, Feedback, RAG) bắt buộc đi qua `ExecutionContext(project_code, tenant_id, ...)`.
   - Khi `tenant_id == "default"`: chỉ được thấy tài nguyên `default`, tuyệt đối không gom tài nguyên chi nhánh khác (`loc_*`).
   - Khi `tenant_id` cụ thể khác `default`: được thấy tài nguyên riêng của tenant đó + `default`. Cấm rò rỉ chéo giữa hai chi nhánh.
   - **No Cross-Project Fallback:** thiếu config cho `project_code` thì giữ rỗng/trả lỗi rõ ràng, không bốc dữ liệu dự án khác.
3. **Single Source of Truth & No Legacy Shims:**
   - Không tạo router/file bắc cầu kiểu "tương thích ngược" (`compat_router`, shim cũ). Khi đổi thiết kế thì cập nhật trực tiếp toàn bộ điểm gọi và xóa code cũ.
4. **Một Pipeline Thực Thi Duy Nhất:**
   - `/api/agent/chat`, `/api/agent/stream` (SSE) và `/v1/chat/completions` chỉ là 3 adapter đầu ra bọc quanh cùng 1 execution pipeline.

---

## 2. An Toàn & Bảo Mật

1. **Không dùng `eval()` / `exec()`:** công cụ tính toán bắt buộc dùng AST parser an toàn.
2. **Fail-fast secrets:** không đặt mật khẩu/API key mặc định nguy hiểm trong code (`config.py` phải đọc từ biến môi trường).
3. **Bảo vệ API nội bộ:** mọi endpoint nội bộ đi qua `verify_client_api_key` (`Authorization: Bearer` hoặc `x-api-key`).
4. **Default-deny:** thiếu quyền RBAC thì chặn; tool ghi/xóa phải khai báo rõ `access_level` (`write` / `destructive`).
5. **Anti-Loop & Termination Rule:** khi tool hoặc worker đã trả kết quả (thành công hoặc lỗi), Supervisor phải dừng và tổng hợp câu trả lời ngay lượt đó — cấm retry loop vô nghĩa.

---

## 3. Quy Trình Làm Việc Theo Slice

1. **Đọc đúng tài liệu trước khi code:**
   - `AGENTS.md` (file này)
   - `docs/ARCHITECTURE.md` (ranh giới module & contract lõi)
   - `docs/ROADMAP.md` (chỉ thực hiện đúng **Slice hiện tại** được giao)
2. **Contract trước, logic sau:** luôn định nghĩa Pydantic schema / `Protocol` interface trước khi viết implementation.
3. **Không làm tràn phạm vi:** không tự ý code trước tính năng của Slice sau.
4. **Code xong phải kèm test:** mỗi Slice bắt buộc có test tự động (unit/integration) và pass lệnh test nghiệm thu và đặc biệt chờ người dùng xác nhận pass slice trước khi đánh dấu `[x]` trong `docs/ROADMAP.md`.

---

## 4. Quy Ước Code & Ngôn Ngữ

- Giải thích các khối xử lý quan trọng bằng comment dạng:
  `#//- comment bằng tiếng việt có dấu và viết thường hết`
- Trên đầu mỗi file code phải có comment `#//-` giải thích ngắn gọn chức năng chính của file đó.
- Giao tiếp, giải thích và commit message bằng tiếng Việt có dấu, ngắn gọn, trung thực.
- Type safety đầy đủ (type hint Python rõ ràng, Pydantic v2 cho input/output DTO).
- **Cấm hardcode magic string cho tập giá trị đóng:** mọi định danh/trạng thái dùng lại nhiều nơi (intent, routing layer, access level, tool access/source/execution mode, tên built-in tool, skip reason, `DEFAULT_TENANT_ID`...) phải khai báo tập trung bằng `StrEnum` hoặc hằng số trong `apps/agent-server/app/core/enums.py` rồi import dùng chung, cấm gõ chuỗi trần rải rác nhiều file.
