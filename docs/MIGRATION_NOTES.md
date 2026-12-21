# Ghi Chú Di Chuyển (`knowledge-server` & `ragflow-docker`)

Hai service dưới đây đã được sao chép từ hệ thống cũ (đã loại bỏ `.env`, `__pycache__`, `*.pyc`, `*.log`, `ragflow-logs`):
- `apps/knowledge-server`
- `infra/ragflow-docker`

---

## Việc Cần Làm Khi Chạy Thật (Chủ Yếu Ở Slice 8)

1. **Tạo lại file `.env` riêng cho môi trường mới:**
   - Copy từ `.env.example` của `apps/knowledge-server` và `infra/ragflow-docker`.
   - Tuyệt đối không commit file `.env` lên Git.

2. **4 điểm nhỏ nên dọn trong `apps/knowledge-server`:**
   - **Bỏ `api_v1_compat_router`** trong `apps/knowledge-server/main.py` — chỉ giữ `api_v1_router` duy nhất để giữ API contract sạch.
   - **Bỏ giá trị mặc định nhạy cảm** trong `apps/knowledge-server/core/config.py` (`API_KEY`, `MYSQL_PASSWORD` đang có default cứng) → bắt buộc đọc từ `.env`, thiếu thì báo lỗi lúc start.
   - **Siết CORS & `/health`** trong `apps/knowledge-server/main.py` — không để `allow_origins=["*"]` kèm `allow_credentials=True` ở prod, và không trả thẳng `mysql_host` / `mysql_port` / `mysql_database` trong `/health`.
   - **Đồng bộ `llm_client.py` (tùy chọn):** sau khi `agent-server` ổn định, có thể chuẩn hóa contract gọi LLM để gom theo dõi token/chi phí về 1 mối.

3. **Kết nối với `agent-server` mới:**
   - Không gọi trực tiếp RAGFlow/HTTP rải rác trong tool. Mọi giao tiếp đi qua `KnowledgeClient` duy nhất trong `apps/agent-server/app/knowledge/`.
   - Truyền rõ `Authorization: Bearer <API_KEY>` (hoặc `x-api-key`) kèm `project_code`, `tenant_id`.
   - Thống nhất chung Docker network và Redis URL giữa `agent-server`, `knowledge-server` và `ragflow-docker`.
