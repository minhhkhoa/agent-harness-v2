# Kiến Trúc Tổng Thể — Agent Harness v2

## 1. Sơ Đồ Luồng Xử Lý Chuẩn

```text
Client (Web / App / OpenAI SDK / Gateway)
        │
        ▼
[API Adapters]  /api/agent/chat  |  /api/agent/stream (SSE)  |  /v1/chat/completions
        │  (verify_client_api_key + dựng ExecutionContext)
        ▼
[Guardrails: Input Guard + PII Vault]
        │
        ▼
[Intent Router 3 tầng (Regex + BM25 + Vocab)] ──► [Dynamic Tool Filter + RBAC Tool]
        │
        ▼
[Single Execution Pipeline / LangGraph StateGraph]
   ├── Supervisor (Single-Turn Flattening + Anti-Loop)
   ├── Virtual Workers (Structured Handoff JSON + Context Isolation)
   ├── HITL Interrupt (tạm dừng với tool destructive)
   ├── ToolRegistry ──► Built-in | HTTP (PROXY/DIRECT + Circuit Breaker) | MCP Client
   ├── KnowledgeClient ──► knowledge-server / RAGFlow
   └── MemoryProvider ──► Short-term (Redis) + Long-term (Semantic / Episodic)
        │
        ▼
[Guardrails: Output Guard + PII Unmask] ──► [RedactedThinkingBuffer (stream)]
        │
        ▼
[Observability (OTel/Langfuse) + Usage Analytics + Feedback Loop -> Evals]
```

---

## 2. Cấu Trúc Đề Xuất Cho `apps/agent-server`

```text
apps/agent-server/
├── app/
│   ├── api/            # chat, stream, openai_compat, registry, feedback, usage, logs, evals, hitl
│   ├── core/           # config (fail-fast env), context, security, errors
│   ├── authz/          # rbac 3 tầng (agent, tool, plugin, mcp) + role_policy
│   ├── llm/            # LLMGateway, 3-tier fallback, tool_call_recovery, usage_tracker, cache
│   ├── prompts/        # jinja2 templates + builder
│   ├── guardrails/     # input_guard, pii_vault, tool_arg_guard, output_guard, policy, audit
│   ├── tools/          # contract, registry, circuit_breaker, builtin/, http_executor/, mcp_client/
│   ├── plugins/        # manifest schema, loader, tenant binder
│   ├── memory/         # contract, short_term (redis), summarizer, long_term (semantic/episodic)
│   ├── routing/        # intent_router (regex/bm25/vocab), tool_filter
│   ├── runtime/        # graph_builder, supervisor, virtual_team, handoff, hitl, dispatchers
│   ├── knowledge/      # KnowledgeClient kết nối knowledge-server & ragflow
│   ├── feedback/       # feedback_store, csat, golden_dataset_exporter
│   ├── analytics/      # usage_store, cost_estimator, budget_guard
│   ├── observability/  # otel_tracer, structured_logger, thinking_redactor
│   └── web/            # playground & log viewer
├── tests/              # unit/ + integration/ + contracts/
├── pyproject.toml
└── .env.example
```

---

## 3. Năm Contract Lõi Phải Chốt Trước Khi Viết Logic

Định nghĩa sạch 5 contract này ngay ở Slice 1–4 giúp mở rộng MCP, Plugin, HITL, Long-term Memory mà không phải sửa core:

1. **`ExecutionContext` (bất biến — truyền từ API xuống tận cùng):**
   - `project_code: str`
   - `tenant_id: str` (mặc định `"default"`)
   - `user_id: Optional[str]`
   - `staff_id: Optional[str]`
   - `role_code: Optional[str]`
   - `is_staff: bool`
   - `allowed_agent_ids: Optional[list[str]]`
   - `session_id: str`
   - `trace_id: str`
   - `channel: str`

2. **`LLMGateway` (Protocol):**
   - `invoke(messages, tools, context, feature) -> LLMResponse`
   - `stream(messages, tools, context, feature) -> AsyncIterator[LLMChunk]`
   - Tự xử lý 3-tier fallback, `text_tool_call_recovery` (kèm check phạm vi project) và ghi usage.

3. **`ToolContract`:**
   - `name`, `description`, `input_schema`
   - `access_level`: `"read" | "write" | "destructive"`
   - `source`: `"builtin" | "http" | "mcp"`
   - `execution_mode`: `"local" | "proxy" | "direct"`
   - `timeout_seconds`, `requires_hitl: bool`

4. **`MemoryProvider` (Protocol):**
   - Short-term: `load_window(ctx)`, `save_checkpoint(ctx, state)`, `summarize_if_needed(ctx)`
   - Long-term (Slice 10): `recall(ctx, query)`, `remember(ctx, facts)`, `forget_user(ctx)`

5. **`KnowledgeClient` (Protocol):**
   - `search(ctx, query, dataset_ids, top_k) -> list[KnowledgeChunk]`
   - `health() -> bool`
   - Tách biệt hoàn toàn `agent-server` khỏi chi tiết triển khai của `knowledge-server` / RAGFlow.

---

## 4. Ranh Giới Phân Tầng RBAC (3 Tầng Ưu Tiên)

1. **Tầng 3 (cao nhất):** `allowed_agent_ids` gửi tường minh trong request runtime.
2. **Tầng 2:** `allowed_roles` gắn trực tiếp trên metadata Agent, hoặc `role_agent_map` trong `role_policy`.
3. **Tầng 1:** `access_level` (`PUBLIC` < `INTERNAL` < `ADMIN`) đối chiếu với `admin_roles` / `internal_roles` (fallback `is_staff`).
4. **Mở rộng v2:** áp dụng thêm RBAC ở cấp **Tool / Plugin / MCP** theo `access_level` (`read` / `write` / `destructive`).
