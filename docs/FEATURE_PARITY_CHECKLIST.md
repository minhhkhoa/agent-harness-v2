# Bảng Kiểm Kê Tính Năng (Feature Parity Checklist)

> Dùng để đối chiếu 1-1 mọi tính năng thực tế từ `agent_brain` cũ sang `agent-harness-v2`. Chỉ tick `[x]` khi đã có **code + test PASS** ở repo mới.

---

## 1. Core, Multi-Tenant & Registry (Slice 1)

- [x] `ExecutionContext` bất biến (`project_code`, `tenant_id`, `user_id`, `staff_id`, `role_code`, `is_staff`, `allowed_agent_ids`, `session_id`, `trace_id`, `channel`)
- [x] Xác thực API nội bộ `verify_client_api_key` (`Authorization: Bearer` / `x-api-key`)
- [x] `BaseToolHttpClient` dùng chung connection pool + đóng sạch lúc shutdown
- [x] Kế thừa phân cấp `tenant_id`: `default` chỉ thấy `default`; `loc_01` thấy `default + loc_01`, cấm rò rỉ chéo `loc_02`
- [x] Không fallback chéo `project_code`
- [x] `POST /api/agent/sync` (`agent`, `tool`, `agents`, `tools`, `delete_agent_ids`, `delete_tool_ids`, `rag_datasets`, `role_policy`, `guardrails_policy`)
- [x] `GET /api/agent/ecosystem`
- [x] `GET /sync/status?full=true`, `GET /agent/{id}`, `GET /tool/{id}`
- [x] CRUD riêng (`GET` / `PUT` / `DELETE`) cho `role_policy` và `guardrails_policy`
- [x] RBAC 3 tầng ưu tiên (`allowed_agent_ids` → `allowed_roles` → `access_level` + `role_policy` fallback `is_staff`)

## 2. LLM Gateway & Tool Call Recovery (Slice 1)

- [x] 3-Tier LLM Fallback (DeepSeek → FansipanLLM → OpenAI)
- [x] `text_tool_call_recovery` hỗ trợ JSON / Python / XML/Markdown
- [x] Kiểm tra phạm vi `_is_tool_allowed_for_project` khi recover tool call

## 3. API Adapters, Streaming & Prompts (Slice 2)

- [x] 1 execution pipeline dùng chung cho Sync / Stream / OpenAI-compat
- [x] `POST /api/agent/chat` (Sync)
- [x] `POST /api/agent/stream` (SSE real-time)
- [x] `POST /v1/chat/completions` & `GET /v1/models` (OpenAI-compatible)
- [x] `_session_has_history` & `_select_new_messages` (chống nhân đôi lịch sử khi client OpenAI gửi lại full `messages[]`)
- [x] `PromptBuilder` Jinja2 (`base_agent.jinja2`, channel persona, múi giờ động từ `DEFAULT_TIMEZONE` trong `.env` / `ExecutionContext.timezone`)
- [x] `RedactedThinkingBuffer` lọc `<think>...</think>`, `<|channel>thought...`
- [x] `clean_voice_stream_seg` (làm sạch text cho chế độ Voice/TTS stream)
- [x] `format_step_info` (lấy tên/mô tả tool thân thiện từ metadata Redis)
- [x] `/logs` (có auth riêng, raw console logs, SSE log stream) & `/playground`

## 4. Short-Term Memory & Usage Analytics (Slice 3)

- [x] Redis Checkpointer phân lập `agent_brain:{project_code}:{tenant_id}:cp:*`
- [x] Sliding Window (`MAX_HISTORY_MESSAGES`, mặc định 60)
- [x] Background Auto Summarizer có distributed Redis lock chống race condition
- [x] `GET /api/agent/usage` (lọc `project_code`, `tenant_id`/`all`, `start_date`, `end_date`, `month`)
- [x] `usage_feature` tracking theo từng worker/agent
- [x] Trả `UsageSummaryDTO` (`model_breakdown`, `llm_calls`) trong `ChatResponse`

## 5. Tools & Image Pipeline (Slice 4)

- [x] `calculate_math` dùng AST parser (cấm `eval()`)
- [x] `get_current_time` & `calculate_relative_date` (nhận múi giờ động từ `ExecutionContext.timezone` / `DEFAULT_TIMEZONE`)
- [x] `search_web` (Tavily + DuckDuckGo fallback) & `fetch_web_page(url)`
- [x] `analyze_image` + chống **SSRF** (chặn private/tunnel URL) + validate mime & nén ảnh + `resolve_image_to_data_uri` + `format_safe_image_history_text`
- [x] Declarative HTTP Tools mode `PROXY` (header `X-Tenant-Id`, `X-Staff-Id`, `x-session-id`, `x-tool-call-id`) & mode `DIRECT`
- [x] **403 Forbidden Intent Classifier** (`_classify_forbidden_intent`)
- [x] _(Mới v2)_ Circuit Breaker + Rate Limit per tenant
- [x] _(Mới v2)_ **MCP Client Adapter** (stdio / SSE / Streamable HTTP)

## 5.5. Chuẩn Xác Thực Tool `PROXY` (Slice 4.5)

- [x] _(Mới v2)_ `resolve_proxy_signing_secret` đọc secret riêng theo `project_code` từ `.env` (`PROXY_SIGNING_SECRETS` / fallback `PROXY_SIGNING_SECRET_<PROJECT_CODE>`), cấm lưu raw secret trong Redis
- [x] _(Mới v2)_ Ký & verify **HMAC-SHA256** (`X-Timestamp`, `X-Signature`) chống giả mạo và chống replay attack (`PROXY_SIGNATURE_TTL_SECONDS`, `hmac.compare_digest`)
- [x] _(Mới v2)_ Serialize JSON body một lần (`content=body_bytes`) đảm bảo chữ ký khớp 100% với payload gửi đi (cả `POST` unicode lẫn `GET` query params)
- [x] _(Mới v2)_ Chặn giả mạo `X-Timestamp` / `X-Signature` từ `metadata.headers` và fail-fast khi bật `PROXY_REQUIRE_SIGNATURE` mà thiếu secret
- [x] _(Mới v2)_ **Pass-Through User Token** in-memory qua `ContextVar` (`use_pass_through_token`): chỉ gắn `Authorization: Bearer <token>` ở `PROXY`, không rò sang `DIRECT`, không lưu Redis/log
- [x] _(Mới v2)_ Tài liệu & snippet FastAPI mẫu cho service khách (`docs/PROXY_AUTH_GUIDE.md`)

## 6. Intent Routing & Dynamic Tool Filtering (Slice 5)

- [x] Router 3 tầng không tốn LLM: Regex + BM25 + Vocab Extractor động từ Redis
- [x] Đủ 7 intent: `CHITCHAT`, `MATH`, `DATE`, `KNOWLEDGE`, `ACTION`, `IMAGE_ANALYSIS`, `COMPLEX`
- [x] `resolve_tool_routing_role`
- [x] Xử lý đa ngôn ngữ (bao gồm tiếng Việt, tiếng Anh và mở rộng qua locale/metadata): chuẩn hóa dấu khi cần (`strip_accents`), `extract_active_clauses` (mệnh đề phủ định), `detect_generic_entity`
- [x] Dialogue state: `_has_pending_confirmation`, `_check_dialogue_state_continuation`, `_check_inquiry_dominance`
- [x] _(Mới v2)_ RBAC lọc thêm ở tầng Tool (`read` / `write` / `destructive`)

## 7. Feedback Loop & Evals (Slice 6)

- [x] `save_trace_snapshot` lưu snapshot lượt chạy trên Redis
- [x] `POST /api/agent/feedback` & `GET /api/agent/feedback` (CSAT, filter `rating`, `has_correction`, pagination)
- [x] `GET /api/agent/feedback/export` (`json` / `jsonl`)
- [x] _(Mới v2)_ `evals/` CLI runner (Routing, Tool Precision/Recall, LLM-as-a-Judge)

## 8. Multi-Agent, Handoff & HITL (Slice 7)

- [x] Dynamic `StateGraph` (LangGraph) hỗ trợ **Direct Agent** và **Virtual Team** (`resolve_target`)
- [x] Single-Turn Flattening
- [x] **Pre-RAG Node** tự động nạp tri thức trước khi vào Supervisor
- [x] 3 built-in virtual workers: `web_researcher`, `analyst`, `image_analyst`
- [x] Anti-Loop & Termination Rule (dừng ngay khi tool/worker trả kết quả hoặc lỗi)
- [x] Handoff tracking (`record/get/clear_session_handoff`) + `validate_handoff` kiểm tra RBAC
- [x] _(Mới v2)_ **Structured Handoff Contract** (JSON) + Context Isolation + Tool Output Compression
- [x] _(Mới v2)_ **HITL** (Redis `PendingApproval` + atomic Lua CAS + `POST /api/agent/resume`)

## 9. Knowledge Engine & RAG (Slice 8)

- [ ] `apps/knowledge-server` (MarkItDown, Dual-Agent Generator/Verifier + Rule-based Fallback, 3-tier storage, Inspection API, Dynamic Knowledge LLM)
- [ ] `KnowledgeClient` duy nhất trong `agent-server`
- [ ] `search_rag` (parallel datasets, RAG cache, direct retrieval, chitchat guardrail, self-healing dataset ID)

## 10. Guardrails 4 Tầng (Slice 9)

- [ ] `guardrails_policy` động qua Redis (`injection_enabled`, `injection_threshold`, `pii_enabled`, `pii_types`, `pii_ttl_seconds`, `output_unmask_mode`, `block_secret_leak`)
- [ ] Input Guard (`normalize_for_guard` chống né regex + Prompt Injection)
- [ ] PII Vault (`_luhn_valid`, `mask_messages`, `unmask_payload`, 3 chế độ `full`/`partial`/`keep_masked`)
- [ ] _(Mới v2)_ **Tool Arg Guard** (kiểm tra tham số trước khi execute)
- [ ] Output Guard (sync + **`StreamingOutputGuardBuffer`** cho SSE)
- [ ] _(Mới v2)_ **Guardrail Audit Log** (không lưu raw secret)

## 11. Mở Rộng Harness Hiện Đại (Slice 10 → 11)

- [ ] _(Mới v2)_ **Plugin Manifest** bật/tắt theo `(project_code, tenant_id)`
- [ ] _(Mới v2)_ **Long-Term Memory** (Semantic + Episodic) cô lập theo `(project_code, tenant_id, user_id)` + API xóa
- [ ] _(Mới v2)_ **OpenTelemetry / Langfuse** export trace
- [ ] _(Mới v2)_ Prompt Caching / Semantic Caching & Budget Guard theo tenant
- [ ] _(Mới v2)_ Load test concurrency kiểm tra không rò `ContextVar` + Shadow Run
