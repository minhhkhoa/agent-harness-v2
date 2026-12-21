# Agent Harness v2

Dự án dựng lại **Agent Harness** từ đầu theo kiến trúc sạch, module hóa, metadata-driven và sẵn sàng cho production (multi-project, multi-tenant, RBAC 3 tầng, MCP, Plugin, Guardrails 4 tầng, Evals, Structured Handoff, HITL, Long-term Memory).

## Cấu Trúc Dự Án

```text
agent-harness-v2/
├── apps/
│   ├── agent-server/         # Đang để rỗng — sẽ xây mới từ Slice 0 -> Slice 11
│   └── knowledge-server/     # Copy từ dự án cũ (MarkItDown, Dual-Agent Normalizer, RAGFlow)
├── infra/
│   └── ragflow-docker/       # Copy từ dự án cũ (hạ tầng RAGFlow)
├── evals/                    # Golden datasets, evaluators, CLI runner (từ Slice 6)
├── docs/
│   ├── ARCHITECTURE.md            # Kiến trúc tổng thể, ranh giới module & 5 interface lõi
│   ├── ROADMAP.md                 # Lộ trình 12 Slice (0 -> 11) kèm bài test nghiệm thu
│   ├── FEATURE_PARITY_CHECKLIST.md # Bảng kiểm kê 1-1 toàn bộ tính năng từ hệ thống cũ
│   ├── API_CONTRACTS.md           # Danh sách toàn bộ endpoint & header chuẩn
│   ├── NEW_CAPABILITIES_SPEC.md   # Đặc tả MCP, Plugin, HITL, Evals, Guardrails, Memory
│   ├── AI_WORKFLOW.md             # Cách giao prompt cho AI coding theo từng Slice
│   └── MIGRATION_NOTES.md         # Lưu ý khi kết nối knowledge-server & ragflow-docker
├── AGENTS.md                 # Luật cứng bắt buộc cho mọi AI coding
└── README.md
```

## Tài Liệu Nên Đọc Trước

1. [AGENTS.md](./AGENTS.md) — quy tắc kiến trúc, bảo mật và quy trình làm việc.
2. [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) — bức tranh toàn cảnh & contract lõi.
3. [docs/ROADMAP.md](./docs/ROADMAP.md) — lộ trình triển khai từng lát cắt + tiêu chí PASS.
4. [docs/AI_WORKFLOW.md](./docs/AI_WORKFLOW.md) — mẫu prompt điều phối AI từng bước.
5. [docs/MIGRATION_NOTES.md](./docs/MIGRATION_NOTES.md) — các điểm cần chỉnh khi nối 2 service đã bê sang.

## Bắt Đầu Nhanh (Slice 0)

Hiện `apps/agent-server/` đang là thư mục rỗng. Hãy bắt đầu theo **Slice 0** trong `docs/ROADMAP.md`:
- Dựng khung FastAPI + `pyproject.toml` + `pytest` + Redis local + `GET /health`.
- Lưu ý: `.env` thật **không** được copy sang repo mới; hãy tự tạo `.env` từ `.env.example` bên trong từng service.
