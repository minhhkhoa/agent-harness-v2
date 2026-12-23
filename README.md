# Agent Harness v2

Dự án dựng lại **Agent Harness** từ đầu theo kiến trúc sạch, module hóa, metadata-driven và sẵn sàng cho production (multi-project, multi-tenant, RBAC 3 tầng, MCP, Plugin, Guardrails 4 tầng, Evals, Structured Handoff, HITL, Long-term Memory).

## Tiến Độ Hiện Tại

- **Đã hoàn thành:** Slice 0 → Slice 6 (xem chi tiết tại [docs/ROADMAP.md](./docs/ROADMAP.md) và [docs/FEATURE_PARITY_CHECKLIST.md](./docs/FEATURE_PARITY_CHECKLIST.md))
  - Slice 0–2: Khung `agent-server`, Core Context, Redis Registry, RBAC 3 tầng, LLM Gateway 3-tier, Execution Pipeline (Sync/Stream/OpenAI-compat), Prompts, Trace & `/playground`
  - Slice 3: Short-Term Memory (Redis Checkpointer + Auto Summarizer) & Usage Analytics
  - Slice 4 & 4.5: Tool Layer (Built-in + HTTP `PROXY`/`DIRECT` + Circuit Breaker + MCP Client) & ký HMAC-SHA256 + Pass-Through Token
  - Slice 5: Intent Router 3 tầng đa ngôn ngữ, Dynamic Tool Filtering & RBAC tầng Tool
  - Slice 6: Feedback Loop (`save_trace_snapshot`, `POST/GET /api/agent/feedback`, export Golden Dataset `json`/`jsonl`) & Eval Suite v1 (`apps/agent-server/evals/`)
- **Tiếp theo:** Slice 7 — Multi-Agent Graph, Virtual Team, Structured Handoff & HITL

## Cấu Trúc Dự Án

```text
agent-harness-v2/
├── apps/
│   ├── agent-server/         # FastAPI core runtime (app/, evals/, scripts/, tests/)
│   │   ├── app/              # api, core, authz, llm, prompts, tools, memory, routing, runtime, feedback, analytics, observability, web
│   │   ├── evals/            # Eval Suite v1: schemas, metrics, runner, CLI python -m evals.run & datasets/
│   │   └── tests/            # unit/, integration/, contracts/
│   └── knowledge-server/     # Copy từ dự án cũ (MarkItDown, Dual-Agent Normalizer, RAGFlow)
├── infra/
│   └── ragflow-docker/       # Copy từ dự án cũ (hạ tầng RAGFlow)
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

## Tài Liệu Nên Đọc Trước

1. [AGENTS.md](./AGENTS.md) — quy tắc kiến trúc, bảo mật và quy trình làm việc.
2. [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) — bức tranh toàn cảnh & contract lõi.
3. [docs/ROADMAP.md](./docs/ROADMAP.md) — lộ trình triển khai từng lát cắt + tiêu chí PASS.
4. [docs/API_CONTRACTS.md](./docs/API_CONTRACTS.md) — danh sách endpoint & hợp đồng API.
5. [docs/PROXY_AUTH_GUIDE.md](./docs/PROXY_AUTH_GUIDE.md) — chuẩn xác thực HMAC-SHA256 cho service khách.
6. [docs/MIGRATION_NOTES.md](./docs/MIGRATION_NOTES.md) — các điểm cần chỉnh khi nối `knowledge-server` & `ragflow-docker`.

## Bắt Đầu Nhanh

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
