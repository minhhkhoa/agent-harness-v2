# Lộ Trình Triển Khai — Agent Harness v2 (Slice 0 → Slice 11)

> **Quy tắc chuyển bước:** Chỉ đánh dấu `[x]` khi toàn bộ bài test nghiệm thu của Slice đó chạy **PASS** và anh đã kiểm tra kết quả. Không nhảy cóc sang Slice sau khi Slice trước chưa xanh.

---

## Bảng Theo Dõi Tiến Độ

- [x] **Slice 0** — Khung Repo `agent-server`, Hạ Tầng Local & Health Check
- [x] **Slice 1** — Core Context, Redis Registry, RBAC 3 Tầng & LLM Gateway
- [x] **Slice 2** — Execution Pipeline (Sync/Stream/OpenAI-Compat), Prompts & Trace Cơ Bản
- [x] **Slice 3** — Bộ Nhớ Ngắn Hạn (Redis Checkpointer + Summarizer) & Usage Analytics
- [x] **Slice 4** — Tool Layer Thống Nhất (Built-in + HTTP + Circuit Breaker + MCP Client)
- [x] **Slice 4.5** — Chuẩn Xác Thực Tool `PROXY` (HMAC Signature per Project + Pass-Through Token)
- [x] **Slice 5** — Intent Router 3 Tầng, Dynamic Tool Filtering & RBAC Tầng Tool
- [x] **Slice 6** — Feedback Loop, Golden Dataset Export & Eval Suite v1
- [x] **Slice 7** — Multi-Agent Graph, Virtual Team, Structured Handoff & HITL
- [x] **Slice 8** — Kết Nối `knowledge-server` / RAGFlow & Tool `search_rag`
- [ ] **Slice 9** — Guardrails Pipeline Hoàn Chỉnh (4 Tầng), Metadata Gate & Audit Log
- [ ] **Slice 10** — Plugin System & Long-Term Memory
- [ ] **Slice 11** — OpenTelemetry/Langfuse, Caching, Playground Đầy Đủ & Shadow Run

---

## Chi Tiết Từng Slice & Test Nghiệm Thu

### Slice 0 — Khung Repo `agent-server`, Hạ Tầng Local & Health Check

- **Phạm vi:** Dựng `apps/agent-server` (`pyproject.toml`, cấu trúc `app/` theo `ARCHITECTURE.md`, `.env.example`, `pytest`), `docker-compose.yml` (Redis local), endpoint `GET /health`.
- **Test nghiệm thu:** `docker compose up -d redis` xanh; `pytest` chạy pass; `GET /health` trả `200 OK`.

### Slice 1 — Core Context, Redis Registry, RBAC 3 Tầng & LLM Gateway

- **Phạm vi:**
  - `ExecutionContext` bất biến + `verify_client_api_key` + `BaseToolHttpClient` lifecycle (dùng chung connection pool, đóng sạch khi shutdown).
  - Redis Registry + `POST /api/agent/sync` (`agent`, `tool`, `agents`, `tools`, `delete_*`, `rag_datasets`, `role_policy`, `guardrails_policy`) + `GET /api/agent/ecosystem`.
  - API quản trị lẻ trong registry: `GET /sync/status?full=true`, `GET /agent/{id}`, `GET /tool/{id}`, và **CRUD riêng** (`GET`/`PUT`/`DELETE`) cho `role_policy` & `guardrails_policy`.
  - RBAC 3 tầng (`authz/`): `allowed_agent_ids` → `allowed_roles` → `access_level` + `role_policy` (fallback `is_staff`).
  - `LLMGateway`: 3-tier fallback + `text_tool_call_recovery` (hỗ trợ JSON/Python/XML, kèm `_is_tool_allowed_for_project`) + patch tương thích OpenAI nếu cần.
- **Test nghiệm thu:**
  - Cô lập tenant: `default` không thấy `loc_01`; `loc_01` thấy `default + loc_01`, không thấy `loc_02`.
  - Ma trận test đủ 3 tầng RBAC.
  - Mock tier 1 timeout → tự fallback tier 2 → tier 3.
  - Recover XML/Markdown tool call và chặn tool khác project.

### Slice 2 — Execution Pipeline (Sync/Stream/OpenAI-Compat), Prompts & Trace Cơ Bản

- **Phạm vi:**
  - `PromptBuilder` (Jinja2 `base_agent.jinja2`, channel persona, múi giờ động qua `DEFAULT_TIMEZONE` trong `.env` và cho phép override theo `ExecutionContext.timezone` từ service gọi lên).
  - `RedactedThinkingBuffer` lọc `<think>...</think>`, `<|channel>thought...` real-time + `clean_voice_stream_seg` (làm sạch text cho chế độ Voice/TTS stream).
  - 1 pipeline chung cho `POST /api/agent/chat`, `POST /api/agent/stream` (SSE), `POST /v1/chat/completions`, `GET /v1/models` (kèm `_session_has_history` & `_select_new_messages` để tránh nhân đôi lịch sử khi client OpenAI gửi lại full `messages[]`).
  - Trace cơ bản + `format_step_info` (đọc tên/mô tả step từ metadata Redis) + `/logs` (có auth riêng + raw console logs + SSE log stream) + `/playground` bản gọn.
- **Test nghiệm thu:** Gọi đủ 3 API (cả OpenAI SDK); stream mock có `<think>` bị lọc sạch 100%; chat trên `/playground` thấy trace ở `/logs`.

### Slice 3 — Bộ Nhớ Ngắn Hạn & Usage Analytics

- **Phạm vi:**
  - Redis Checkpointer (`agent_brain:{project_code}:{tenant_id}:cp:*`), Sliding Window (`MAX_HISTORY_MESSAGES`), **Background Auto Summarizer** (có distributed Redis lock chống race condition, không block luồng stream).
  - Interface `MemoryProvider` sẵn sàng cho Slice 10.
  - `GET /api/agent/usage` (lọc theo `project_code`, `tenant_id`/`all`, `start_date`, `end_date`, `month`) + `usage_feature` theo worker + trả `UsageSummaryDTO` (`model_breakdown`, `llm_calls`) ngay trong `ChatResponse`.
- **Test nghiệm thu:** Restart server vẫn nhớ mạch chat cùng tenant; đổi `tenant_id` giữ `session_id` không đọc chéo; bơm > 60 tin → summarizer chạy; `/api/agent/usage` thống kê đúng từng tenant/tháng.

### Slice 4 — Tool Layer Thống Nhất (Built-in + HTTP + Circuit Breaker + MCP Client)

- **Phạm vi:**
  - `ToolContract` chung (`read` / `write` / `destructive`, `builtin` / `http` / `mcp`).
  - Built-in: `calculate_math` (AST parser, không `eval()`), `get_current_time`, `calculate_relative_date`, `search_web` (Tavily + DuckDuckGo), `fetch_web_page(url)`, `analyze_image` (**chống SSRF** chặn private/tunnel URL, validate mime + nén ảnh, đổi sang data URI và tách ảnh khỏi lịch sử text để khỏi phình token).
  - Declarative HTTP (`PROXY` kèm `X-Tenant-Id`, `X-Staff-Id`, `x-session-id`, `x-tool-call-id` & `DIRECT`) + **403 Intent Classifier** + **Circuit Breaker** + **Rate Limit per tenant**.
  - **MCP Client Adapter** (stdio / SSE / Streamable HTTP) gắn vào `ToolRegistry`.
- **Test nghiệm thu:** AST math chặn `__import__`; soi header `PROXY` ở mock server; test 2 kịch bản 403; API lỗi liên tục → Circuit Breaker mở; gọi được 1 MCP server mẫu qua `ToolRegistry`.

### Slice 4.5 — Chuẩn Xác Thực Tool `PROXY` (HMAC Signature per Project + Pass-Through Token)

- **Phạm vi:**
  - Chuẩn ký **HMAC-SHA256** per `project_code` (đọc `signing_secret` từ env/secret manager, cấm lưu raw secret trong Redis metadata): tự đính `X-Timestamp` và `X-Signature` (`HMAC(secret, timestamp + method + path + tenant_id + body)`) cho mọi request `PROXY`.
  - Hỗ trợ tùy chọn **Pass-Through User Token** theo từng request (chỉ giữ in-memory trong lượt chạy, cấm lưu Redis/log) → gắn `Authorization: Bearer <token>` khi gọi `PROXY`.
  - Cung cấp tài liệu/helper mẫu để các service khách verify chữ ký + kiểm tra độ lệch `X-Timestamp` chống replay attack.
- **Test nghiệm thu:** Verify chữ ký `HMAC-SHA256` khớp 100% ở mock server; timestamp quá hạn/sai chữ ký bị từ chối; pass-through token chỉ gắn ở `PROXY` (không rò sang `DIRECT`) và không bị ghi vào log/Redis.

### Slice 5 — Intent Router 3 Tầng, Dynamic Tool Filtering & RBAC Tầng Tool

- **Phạm vi:** Intent Router không tốn LLM (Regex + BM25 + Vocab Extractor động từ Redis, kèm `resolve_tool_routing_role`) phân loại 7 nhóm intent (`CHITCHAT`, `MATH`, `DATE`, `KNOWLEDGE`, `ACTION`, `IMAGE_ANALYSIS`, `COMPLEX`). Thiết kế hỗ trợ **đa quốc gia / đa ngôn ngữ** (không khóa cứng riêng tiếng Việt): chuẩn hóa text theo locale (vd: `strip_accents` khi dùng ngôn ngữ có dấu), **xử lý mệnh đề phủ định** `extract_active_clauses` theo rule ngôn ngữ cấu hình động, phát hiện entity, **chờ xác nhận** `_has_pending_confirmation`, **nối mạch hội thoại** `_check_dialogue_state_continuation`, phân biệt hỏi vs hành động `_check_inquiry_dominance`, Dynamic Tool Selector, lọc thêm RBAC tầng Tool.
- **Test nghiệm thu:** Đủ test 7 nhóm intent; latency router < 15ms/câu; user quyền thấp không thấy tool `write`/`destructive`.

### Slice 6 — Feedback Loop, Golden Dataset Export & Eval Suite v1

- **Phạm vi:**
  - `save_trace_snapshot` lưu snapshot lượt chạy trên Redis để gắn kết chính xác với feedback ngay cả khi log console xoay vòng.
  - `POST/GET /api/agent/feedback` (rating `up`/`down`, `reason`, `corrected_answer`, CSAT) + `GET /api/agent/feedback/export` (`json`/`jsonl`).
  - `evals/` CLI runner đo: Routing accuracy/latency, Tool precision/recall, Final answer correctness (LLM-as-a-Judge).
- **Test nghiệm thu:** Submit feedback có `corrected_answer` → export `jsonl` → chạy `python -m evals.run` ra bảng điểm PASS/FAIL. Từ đây dùng Eval làm chốt chặn regression.

### Slice 7 — Multi-Agent Graph, Virtual Team, Structured Handoff & HITL

- **Phạm vi:** Dynamic `StateGraph` (LangGraph) hỗ trợ cả **Direct Agent** lẫn **Virtual Team** (`resolve_target`), **Pre-RAG Node** tự động nạp tri thức trước khi vào Supervisor, Single-Turn Flattening, 3 built-in workers (`web_researcher`, `analyst`, `image_analyst`), **Structured Handoff Contract** (JSON) kèm `validate_handoff` kiểm tra RBAC & `record/get/clear_session_handoff`, Context Isolation, Tool Output Compression, Anti-Loop & Termination Rule, **HITL (`interrupt`/`resume`)** qua `POST /api/agent/resume`.
- **Test nghiệm thu:** Trajectory Eval 20 case multi-agent; worker lỗi `500` → dừng ngay lượt; tool `destructive` pause ở `pending_approval`, `approve` mới chạy, `reject` thì hủy.

### Slice 8 — Kết Nối `knowledge-server` / RAGFlow & Tool `search_rag`

- **Phạm vi:**
  - Dọn nhẹ `apps/knowledge-server` theo `docs/MIGRATION_NOTES.md`.
  - Dựng `KnowledgeClient` trong `agent-server` + tool `search_rag` (parallel datasets, RAG cache, direct retrieval, chitchat guardrail, self-healing dataset ID).
- **Test nghiệm thu:** Nạp `.xlsx`/`.pdf` kiểm tra Verifier bắt sai số; verify Inspection API & RAG cache hit; Eval `KNOWLEDGE` (10 câu đúng số liệu + 5 câu chào hỏi không bắn RAG).

### Slice 9 — Guardrails Pipeline Hoàn Chỉnh (4 Tầng), Metadata Gate & Audit Log

- **Phạm vi:** `guardrails_policy` động qua Redis; đủ 4 chốt runtime: **Input Guard** (chuẩn hóa `normalize_for_guard` chống né regex) → **PII Vault** (`_luhn_valid` cho thẻ tín dụng, masking đệ quy `mask_messages` / `unmask_payload`, 3 chế độ `full`/`partial`/`keep_masked`) → **Tool Arg Guard** → **Output Guard** (cả sync và **`StreamingOutputGuardBuffer`** cho SSE) + **Metadata Gate & Prompt Hardening** (giới hạn độ dài/strip ký tự ẩn/quét injection trên `system_prompt`, `agent.description`, `tool.description` tại `POST /api/agent/sync`, escape thẻ XML cấu trúc trong `PromptBuilder`, bọc `<untrusted_data>` cho tool output & Pre-RAG chống indirect prompt injection) + **Audit Log** (ghi vết bảo mật & lịch sử sửa metadata, không lưu raw secret).
- **Test nghiệm thu:** Red-team Eval 25 case (injection, indirect injection từ tool/metadata sync, phá thẻ XML, leak prompt/secret, SĐT/CCCD, tool arg độc hại); verify 3 chế độ unmask; kiểm tra false-positive thấp.

### Slice 10 — Plugin System & Long-Term Memory

- **Phạm vi:**
  - **Plugin Manifest** (`tools` HTTP/MCP/local + `prompt/skill fragments` + `guardrail rules` + `default config` + `permissions`), bật/tắt per `(project_code, tenant_id)`.
  - **Long-Term Memory** (Semantic + Episodic) cô lập theo `(project_code, tenant_id, user_id)` + API xem/xóa memory user.
- **Test nghiệm thu:** Plugin bật `loc_01` / tắt `loc_02` không rò chéo; nhớ sở thích qua nhiều session cùng user/tenant; xóa memory → session mới không còn nhớ.

### Slice 11 — OpenTelemetry, Caching, Playground Đầy Đủ & Shadow Run

- **Phạm vi:** Export trace **OpenTelemetry** (Langfuse / Arize Phoenix), Prompt/Semantic Caching (tùy chọn), Budget Guard theo tenant, hoàn thiện `/playground` (chọn project/tenant/role, xem handoff tree, HITL, feedback).
- **Test nghiệm thu:** Full Eval Suite 1 lệnh; load test 30–50 concurrent streams nhiều tenant không rò `ContextVar`; shadow run đối chiếu với hệ thống cũ.
