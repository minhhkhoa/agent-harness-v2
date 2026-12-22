# Đặc Tả Hợp Đồng API (`API_CONTRACTS.md`)

> Tất cả endpoint nội bộ (trừ `/health` và `/v1/*` nếu cấu hình khác) bắt buộc xác thực qua `Authorization: Bearer <API_KEY>` hoặc `x-api-key: <API_KEY>`.

---

## 1. Chat & OpenAI-Compatible (Slice 2 & 7)

| Method | Endpoint | Mục đích | Slice |
|---|---|---|---|
| `GET` | `/health` | Kiểm tra trạng thái sống (không lộ host/port DB) | 0 |
| `POST` | `/api/agent/chat` | Chat đồng bộ (trả `reply`, `trace_id`, `usage`, `steps`) | 2 |
| `POST` | `/api/agent/stream` | Chat SSE thời gian thực (đã lọc `<think>` & streaming output guard) | 2 |
| `POST` | `/api/agent/resume` | *(Mới v2)* Tiếp tục graph đang pause bởi HITL (`action: "approve" | "reject"`) | 7 |
| `GET` | `/v1/models` | Danh sách model/agent chuẩn OpenAI | 2 |
| `POST` | `/v1/chat/completions` | Chat tương thích OpenAI SDK (có dedup lịch sử) | 2 |

## 2. Registry, Ecosystem & Policies (Slice 1)

| Method | Endpoint | Mục đích |
|---|---|---|
| `POST` | `/api/agent/sync` | Upsert/delete `agent`, `tool`, `rag_datasets`, `role_policy`, `guardrails_policy` |
| `GET` | `/api/agent/ecosystem` | Xem hệ sinh thái agent/tool/dataset của `(project_code, tenant_id)` |
| `GET` | `/api/agent/sync/status?full=true` | Trạng thái đồng bộ Redis |
| `GET` | `/api/agent/agents/{agent_id}` | Chi tiết cấu hình 1 agent |
| `GET` | `/api/agent/tools/{tool_id}?tenant_id=` | Chi tiết cấu hình 1 tool |
| `GET/PUT/DELETE` | `/api/agent/role-policy/{project_code}` | CRUD riêng chính sách RBAC |
| `GET/PUT/DELETE` | `/api/agent/guardrails-policy/{project_code}` | CRUD riêng chính sách Guardrails |

## 3. Analytics, Feedback & Logs (Slice 2, 3, 6)

| Method | Endpoint | Mục đích |
|---|---|---|
| `GET` | `/api/agent/usage` | Thống kê token/chi phí (`project_code`, `tenant_id`/`all`, `start_date`, `end_date`, `month`) |
| `POST` | `/api/agent/feedback` | Gửi rating `up`/`down`, `reason`, `corrected_answer` |
| `GET` | `/api/agent/feedback` | Danh sách feedback + CSAT |
| `GET` | `/api/agent/feedback/export` | Xuất Golden Dataset (`format=json|jsonl`) |
| `GET` | `/logs`, `/api/logs/*` | Dashboard trace, raw console logs, SSE log stream (auth riêng) |
| `GET` | `/playground` | Giao diện test chat nội bộ |

## 4. Plugins & Long-Term Memory (Slice 10 — Mới v2)

| Method | Endpoint | Mục đích |
|---|---|---|
| `GET/POST/DELETE` | `/api/agent/plugins` | Liệt kê, cài/bật, gỡ plugin theo `(project_code, tenant_id)` |
| `GET/DELETE` | `/api/agent/memory/{user_id}` | Xem hoặc xóa Long-term Memory của user trong phạm vi `(project_code, tenant_id)` |

## 5. Header Chuẩn Khi Gọi HTTP Tool Mode `PROXY` (Slice 4 & 4.5)

- `X-Tenant-Id`: tenant hiện tại
- `X-Staff-Id`: staff_id (nếu có)
- `x-session-id`: mã phiên hội thoại
- `x-tool-call-id`: mã lần gọi tool (phục vụ truy vết & idempotency)
- *(Slice 4.5 — xác thực chuẩn chống giả mạo)*:
  - `X-Timestamp`: unix timestamp (giây) tại thời điểm ký request
  - `X-Signature`: chữ ký `HMAC-SHA256(signing_secret_by_project, timestamp + method + path + tenant_id + body)` (cấm lưu `signing_secret` thô trong Redis metadata)
  - `Authorization: Bearer <token>` *(tùy chọn)*: pass-through token người dùng theo từng request (chỉ giữ in-memory trong lượt chạy, không lưu Redis/log)
