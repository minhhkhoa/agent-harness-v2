# Hướng Dẫn Điều Phối AI Coding (`AI_WORKFLOW.md`)

## Vòng Lặp 4 Bước Cho Mỗi Slice

1. **Bước 1 — Chốt Contract (Interface/Schema):**
   Bảo AI viết Pydantic schema và `Protocol` trước, **chưa viết logic**. Anh duyệt nhanh tên hàm, input/output và quy tắc tenant isolation.
2. **Bước 2 — Implement + Unit/Integration Test:**
   Chỉ giao đúng **1 Slice** (hoặc nửa Slice nếu lớn). Yêu cầu AI viết kèm test nghiệm thu tương ứng.
3. **Bước 3 — Anh Tự Chạy Kiểm Tra:**
   Chạy lệnh `pytest` / `evals` / test API thực tế ghi trong `docs/ROADMAP.md`. Thấy PASS thật mới chốt.
4. **Bước 4 — Đánh Dấu Tiến Độ & Commit:**
   Đổi `[ ]` thành `[x]` ở Slice vừa xong trong `docs/ROADMAP.md`, commit mốc sạch sẽ rồi mới qua Slice tiếp theo.

---

## Mẫu Prompt Chuẩn Để Giao Việc Cho AI

```text
Hãy đọc AGENTS.md, docs/ARCHITECTURE.md và mục Slice X trong docs/ROADMAP.md.
Chỉ thực hiện đúng phạm vi của Slice X (không làm trước Slice sau).

Bước 1: Đề xuất danh sách file sẽ tạo/sửa và các interface/schema chính trước khi code.
Bước 2: Sau khi tôi đồng ý, viết code sạch (kèm comment #//- tiếng việt thường) và đầy đủ test nghiệm thu.
Bước 3: Chạy test, báo cáo kết quả trung thực và dừng lại chờ tôi xác nhận.
```

---

## Dấu Hiệu Cảnh Báo Cần Chặn Ngay Khi AI Code

- AI tự ý hardcode tên miền nghiệp vụ hoặc tool name cụ thể.
- AI thêm file "tương thích ngược" / `compat_router` dù dự án mới hoàn toàn.
- AI viết xong nhưng bỏ qua test hoặc mock quá tay làm test không kiểm tra đúng logic cô lập tenant.
- AI sửa lan sang thư mục/service ngoài phạm vi Slice đang giao (ví dụ chưa tới Slice 8 đã sửa `apps/knowledge-server`).
