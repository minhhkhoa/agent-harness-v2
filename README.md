# Agent Harness v2

Nền tảng lõi **AI Agent Runtime** đa dự án (multi-project), đa chi nhánh (multi-tenant) và **100% metadata-driven** — được xây dựng lại từ đầu theo kiến trúc sạch, module hóa và sẵn sàng cho môi trường production.

---

## 1. Hệ thống này là gì?

**Agent Harness v2** là tầng điều phối trung tâm (harness) nằm giữa ứng dụng của bạn (Web, Mobile, CRM, ERP, Chatbot...) và các mô hình ngôn ngữ lớn (LLM). Thay vì viết cứng prompt, công cụ hay quy tắc phân quyền vào mã nguồn cho từng sản phẩm, toàn bộ Agent, Tool, RBAC Policy, Guardrails và tri thức đều được nạp động qua **metadata (Redis / API sync)**.

Hệ thống cung cấp **một pipeline thực thi duy nhất** với 3 đầu ra chuẩn:
- `POST /api/agent/chat` (JSON đồng bộ)
- `POST /api/agent/stream` (SSE real-time)
- `POST /v1/chat/completions` (tương thích OpenAI SDK)

## 2. Hệ thống giúp gì?

- **Triển khai nhiều dự án & chi nhánh trên 1 hạ tầng duy nhất:** cô lập dữ liệu tuyệt đối theo `(project_code, tenant_id)` — chi nhánh này không thể thấy dữ liệu hoặc tài nguyên của chi nhánh khác.
- **Kiểm soát chặt chẽ quyền hạn & rủi ro:** phân quyền **RBAC 3 tầng** (cấp Agent + cấp Tool `read`/`write`/`destructive`), **chốt duyệt tay HITL** (`approve`/`reject`) trước khi thực thi thao tác nhạy cảm, và ký xác thực **HMAC-SHA256** khi gọi API nghiệp vụ nội bộ.
- **Tiết kiệm chi phí & tăng tốc phản hồi:** định tuyến ý định (**Intent Router 3 tầng**) không tốn token LLM, lọc tool động theo ngữ cảnh, tự động tóm tắt hội thoại nền (Auto Summarizer) và dự phòng LLM 3 tầng (3-tier fallback).
- **Dễ kiểm thử, giám sát và cải tiến liên tục:** có sẵn `/playground` để test trực quan, `/logs` xem trace real-time, thống kê token/chi phí theo tenant, **Feedback Loop** xuất Golden Dataset và bộ **Eval Suite v1** chạy regression tự động.

## 3. Có thể ứng dụng vào đâu?

Vì lõi hoàn toàn **generic** (không gắn cứng nghiệp vụ cụ thể), hệ thống có thể cắm vào hầu hết bài toán thực tế:
- **CSKH & Bán hàng đa kênh:** tư vấn sản phẩm, kiểm tra tồn kho, tra cứu đơn hàng, hỗ trợ đổi trả theo từng chi nhánh/cửa hàng.
- **Vận hành nội bộ (Staff / Manager / Admin):** tạo đơn, cập nhật trạng thái, điều chỉnh kho, xem báo cáo doanh thu, gửi thông báo cho khách — mỗi vai trò chỉ thấy đúng tool được cấp quyền.
- **Hệ thống SaaS đa khách hàng (Multi-tenant):** mỗi khách hàng/chi nhánh có bot, dữ liệu, kho tri thức và chính sách riêng trên cùng một server.
- **Trợ lý đa tác nhân (Multi-Agent) cho quy trình phức tạp:** Supervisor điều phối các worker chuyên biệt (tra cứu web, phân tích dữ liệu, phân tích ảnh, thao tác DB/API) kèm cơ chế HITL cho thao tác nguy hiểm như hủy đơn, hoàn tiền, khóa tài khoản.
- **Trợ lý tri thức doanh nghiệp (RAG):** sẵn sàng tích hợp `knowledge-server` / RAGFlow để trả lời dựa trên tài liệu nội bộ (`.pdf`, `.xlsx`, chính sách...).

## 4. Công nghệ nổi bật

| Nhóm | Công nghệ / Giải pháp |
| --- | --- |
| **Backend & API** | Python 3.10+, **FastAPI**, Uvicorn, **Pydantic v2** / `pydantic-settings` |
| **Điều phối AI Agent** | **LangGraph** (`StateGraph` động cho `direct_agent` & `virtual_team`), Structured Handoff JSON, **HITL** (`POST /api/agent/resume`) |
| **LLM & Tooling** | **OpenAI SDK** (LLM Gateway 3-tier fallback + text tool call recovery), **MCP Client** (`mcp`: stdio / SSE / Streamable HTTP), HTTP `PROXY`/`DIRECT` + **Circuit Breaker** + ký **HMAC-SHA256**, AST math an toàn (không dùng `eval()`) |
| **Memory & Cache** | **Redis** (Registry metadata, Checkpointer ngắn hạn, Distributed Lock cho Auto Summarizer, HITL Approval Store, Trace Snapshot) |
| **Routing & Prompt** | **Intent Router 3 tầng** đa ngôn ngữ (Regex + BM25 + Vocab Extractor), Dynamic Tool Filtering, **Jinja2** templates |
| **Media & Search** | **Pillow** (validate/nén ảnh, chống SSRF khi phân tích ảnh), `duckduckgo-search`, `httpx` |
| **Kiểm thử & Đánh giá** | **pytest**, `pytest-asyncio`, **Eval Suite v1** (routing accuracy/latency, tool precision/recall, LLM-as-a-Judge) |
| **Tri thức (tích hợp sẵn cấu trúc)** | `knowledge-server` (MarkItDown, Dual-Agent Normalizer) & **RAGFlow** (`infra/ragflow-docker`) |

## 5. Tiến Độ Hiện Tại

- **Đã hoàn thành:** Slice 0 → Slice 7 (xem chi tiết tại [docs/ROADMAP.md](./docs/ROADMAP.md) và [docs/FEATURE_PARITY_CHECKLIST.md](./docs/FEATURE_PARITY_CHECKLIST.md))
  - Slice 0–2: Khung `agent-server`, Core Context, Redis Registry, RBAC 3 tầng, LLM Gateway 3-tier, Execution Pipeline (Sync/Stream/OpenAI-compat), Prompts, Trace, `/logs` & `/playground`
  - Slice 3: Short-Term Memory (Redis Checkpointer + Auto Summarizer) & Usage Analytics
  - Slice 4 & 4.5: Tool Layer (Built-in + HTTP `PROXY`/`DIRECT` + Circuit Breaker + MCP Client) & ký HMAC-SHA256 + Pass-Through Token
  - Slice 5: Intent Router 3 tầng đa ngôn ngữ, Dynamic Tool Filtering & RBAC tầng Tool
  - Slice 6: Feedback Loop (`save_trace_snapshot`, `POST/GET /api/agent/feedback`, export Golden Dataset `json`/`jsonl`) & Eval Suite v1 (`apps/agent-server/evals/`)
  - Slice 7: Multi-Agent Graph (`direct_agent` / `virtual_team`), Pre-RAG Node, 3 built-in workers (`web_researcher`, `analyst`, `image_analyst`), Structured Handoff & HITL (`POST /api/agent/resume`)
- **Tiếp theo:** Slice 8 — Kết nối `knowledge-server` / RAGFlow & Tool `search_rag` (sau đó là Guardrails 4 tầng, Plugin System + Long-term Memory, OpenTelemetry/Langfuse)

## 6. Cấu Trúc Dự Án

```text
agent-harness-v2/
├── apps/
│   ├── agent-server/         # FastAPI core runtime (app/, evals/, scripts/, tests/)
│   │   ├── app/              # api, core, authz, llm, prompts, tools, memory, routing, runtime, feedback, analytics, observability, web
│   │   ├── evals/            # Eval Suite v1: schemas, metrics, runner, CLI python -m evals.run & datasets/
│   │   └── tests/            # unit/, integration/, contracts/
│   └── knowledge-server/     # MarkItDown, Dual-Agent Normalizer, RAGFlow
├── infra/
│   └── ragflow-docker/       # Hạ tầng RAGFlow
├── docs/
│   ├── ARCHITECTURE.md            # Kiến trúc tổng thể, ranh giới module & 5 interface lõi
│   ├── ROADMAP.md                 # Lộ trình 12 Slice (0 -> 11) kèm bài test nghiệm thu
│   ├── FEATURE_PARITY_CHECKLIST.md # Bảng kiểm kê 1-1 toàn bộ tính năng từ hệ thống cũ
│   ├── API_CONTRACTS.md           # Danh sách toàn bộ endpoint & header chuẩn
│   ├── NEW_CAPABILITIES_SPEC.md   # Đặc tả MCP, Plugin, HITL, Evals, Guardrails, Memory
│   ├── PROXY_AUTH_GUIDE.md        # Hướng dẫn xác thực HMAC-SHA256 cho tool mode PROXY
│   ├── AI_WORKFLOW.md             # Cách giao prompt cho AI coding theo từng Slice
│   └── MIGRATION_NOTES.md         # Lưu ý khi kết nối knowledge-server & ragflow-docker
├── AGENTS.md                 # Luật cứng bắt buộc cho mọi AI coding
└── README.md
```

## 7. Tài Liệu Nên Đọc Trước

1. [AGENTS.md](./AGENTS.md) — quy tắc kiến trúc, bảo mật và quy trình làm việc.
2. [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) — bức tranh toàn cảnh & 5 contract lõi.
3. [docs/ROADMAP.md](./docs/ROADMAP.md) — lộ trình triển khai từng lát cắt + tiêu chí PASS.
4. [docs/API_CONTRACTS.md](./docs/API_CONTRACTS.md) — danh sách endpoint & hợp đồng API.
5. [docs/PROXY_AUTH_GUIDE.md](./docs/PROXY_AUTH_GUIDE.md) — chuẩn xác thực HMAC-SHA256 cho service khách.
6. [docs/MIGRATION_NOTES.md](./docs/MIGRATION_NOTES.md) — các điểm cần chỉnh khi nối `knowledge-server` & `ragflow-docker`.

## 8. Bắt Đầu Nhanh

Tạo file `.env` từ `.env.example` bên trong `apps/agent-server/` (không commit secret thật), sau đó:

```powershell
# 1. Chạy Redis local
docker compose up -d redis

# 2. Chạy kiểm thử tự động
Set-Location apps/agent-server
pytest -q

# 3. Chạy Eval Suite v1 trên bộ regression mẫu
python -m evals.run --dataset evals/datasets/golden_regression_v1.jsonl --min-routing-acc 0.8
```
