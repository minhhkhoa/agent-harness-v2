//- quản lý bật/tắt tool cho chế độ demo và modal xem chi tiết json schema gửi lên llm
import { $, state, setStatus } from "./state.js";
import { getEffectiveToolsForAgent } from "./agents.js";

const STORAGE_KEY = "ahv2_disabled_tools";

//- khôi phục danh sách tool đang tắt từ localStorage khi tải trang
export function loadSavedDisabledTools() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return;
    const arr = JSON.parse(raw);
    if (Array.isArray(arr)) {
      state.disabledTools = new Set(arr.filter((x) => typeof x === "string" && x.trim()));
    }
  } catch (_err) {
    state.disabledTools = new Set();
  }
}

function saveDisabledTools() {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(Array.from(state.disabledTools)));
}

//- lấy danh sách tool hiện hành của agent đang chọn (hoặc toàn bộ builtin + project tools ở chế độ auto)
export function getAvailableDemoTools() {
  const selectedId = $("agentSelect")?.value || "";
  if (selectedId) {
    const agent = state.loadedAgents.find((a) => a.id === selectedId);
    if (agent) return getEffectiveToolsForAgent(agent);
  }
  const byName = new Map();
  for (const bt of state.builtinTools || []) {
    byName.set(bt.name, { ...bt, _origin: "builtin_default" });
  }
  for (const t of state.loadedTools || []) {
    byName.set(t.name, { ...t, _origin: "agent_redis" });
  }
  return Array.from(byName.values());
}

//- trả về danh sách tên tool đang bị tắt trong phạm vi các tool hiện hành
export function getActiveDisabledToolsList() {
  const availableNames = new Set(getAvailableDemoTools().map((t) => t.name));
  if (availableNames.size === 0) {
    return Array.from(state.disabledTools);
  }
  return Array.from(state.disabledTools).filter((name) => availableNames.has(name));
}

export function updateDisabledToolsBanner() {
  const el = $("bannerDisabledTools");
  if (!el) return;
  const tools = getAvailableDemoTools();
  const disabled = getActiveDisabledToolsList();
  if (!disabled.length) {
    el.style.display = "none";
    el.textContent = "";
    return;
  }
  el.style.display = "inline-flex";
  if (tools.length > 0 && disabled.length >= tools.length) {
    el.textContent = `No-Tool Mode (tắt ${disabled.length}/${tools.length})`;
  } else if (disabled.length <= 2) {
    el.textContent = `Đang tắt: ${disabled.join(", ")}`;
  } else {
    el.textContent = `Đang tắt ${disabled.length}/${tools.length} tool`;
  }
}

export function renderDemoToolsPanel() {
  const listEl = $("demoToolsList");
  const countEl = $("demoToolsCount");
  if (!listEl) return;

  const tools = getAvailableDemoTools();
  const disabledSet = state.disabledTools;
  const enabledCount = tools.filter((t) => !disabledSet.has(t.name)).length;
  if (countEl) {
    countEl.textContent = `${enabledCount}/${tools.length} bật`;
  }

  listEl.innerHTML = "";
  if (!tools.length) {
    listEl.innerHTML = '<div class="demo-tool-empty">Chưa nạp tool. Nhập API_KEY rồi bấm Tải lại.</div>';
    updateDisabledToolsBanner();
    return;
  }

  //- sắp xếp đưa builtin lên đầu (calculate_math đầu tiên để tiện demo), sau đó theo tên
  const sorted = [...tools].sort((a, b) => {
    if (a.name === "calculate_math") return -1;
    if (b.name === "calculate_math") return 1;
    const aBuilt = a._origin === "builtin_default" ? 0 : 1;
    const bBuilt = b._origin === "builtin_default" ? 0 : 1;
    if (aBuilt !== bBuilt) return aBuilt - bBuilt;
    return String(a.name).localeCompare(String(b.name));
  });

  for (const tool of sorted) {
    const isEnabled = !disabledSet.has(tool.name);
    const row = document.createElement("div");
    row.className = `demo-tool-item${isEnabled ? "" : " is-disabled"}`;

    const label = document.createElement("label");
    label.className = "demo-tool-toggle";
    label.title = tool.description || tool.name;

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = isEnabled;
    cb.addEventListener("change", () => toggleDemoTool(tool.name, cb.checked));

    const nameSpan = document.createElement("span");
    nameSpan.className = "demo-tool-name mono";
    nameSpan.textContent = tool.name;

    label.append(cb, nameSpan);

    const schemaBtn = document.createElement("button");
    schemaBtn.type = "button";
    schemaBtn.className = "btn btn-ghost btn-xs";
    schemaBtn.textContent = "Schema";
    schemaBtn.title = `Xem các field schema của ${tool.name}`;
    schemaBtn.addEventListener("click", () => openToolSchemaModal(tool.name));

    row.append(label, schemaBtn);
    listEl.appendChild(row);
  }

  updateDisabledToolsBanner();
}

export function toggleDemoTool(toolName, enabled) {
  if (!toolName) return;
  if (enabled) {
    state.disabledTools.delete(toolName);
  } else {
    state.disabledTools.add(toolName);
  }
  saveDisabledTools();
  renderDemoToolsPanel();
  setStatus(enabled ? `Đã bật tool: ${toolName}` : `Đã tắt tool: ${toolName}`);
}

export function disableAllDemoTools() {
  const tools = getAvailableDemoTools();
  for (const t of tools) state.disabledTools.add(t.name);
  saveDisabledTools();
  renderDemoToolsPanel();
  setStatus(`Đã tắt toàn bộ ${tools.length} tool (No-Tool Mode)`);
}

export function enableAllDemoTools() {
  state.disabledTools.clear();
  saveDisabledTools();
  renderDemoToolsPanel();
  setStatus("Đã bật lại toàn bộ tool");
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

//- dựng payload chuẩn openai function calling để người nghe thấy đúng những gì gửi lên llm
function buildOpenAiFunctionSchema(tool) {
  const params = tool.input_schema || tool.parameters || { type: "object", properties: {} };
  return {
    type: "function",
    function: {
      name: tool.name,
      description: tool.description || "",
      parameters: params,
    },
  };
}

let currentModalSchemaJson = "";

export function openToolSchemaModal(toolName) {
  const tool = getAvailableDemoTools().find((t) => t.name === toolName);
  if (!tool) return;
  const backdrop = $("toolSchemaBackdrop");
  const modal = $("toolSchemaModal");
  const titleEl = $("toolSchemaTitle");
  const bodyEl = $("toolSchemaBody");
  if (!backdrop || !modal || !bodyEl) return;

  const isEnabled = !state.disabledTools.has(tool.name);
  const schemaObj = tool.input_schema || tool.parameters || { type: "object", properties: {} };
  const props = schemaObj.properties || {};
  const requiredSet = new Set(Array.isArray(schemaObj.required) ? schemaObj.required : []);
  const llmPayload = buildOpenAiFunctionSchema(tool);
  currentModalSchemaJson = JSON.stringify(llmPayload, null, 2);

  titleEl.textContent = tool.name;

  const paramEntries = Object.entries(props);
  const paramsTableHtml = paramEntries.length
    ? `<table class="schema-table">
        <thead><tr><th>Tham số</th><th>Kiểu</th><th>Bắt buộc</th><th>Mô tả (LLM đọc)</th></tr></thead>
        <tbody>
          ${paramEntries
            .map(([key, spec]) => {
              const s = spec && typeof spec === "object" ? spec : {};
              const req = requiredSet.has(key) ? "Có" : "Không";
              return `<tr>
                <td class="mono">${escapeHtml(key)}</td>
                <td class="mono">${escapeHtml(s.type || "any")}</td>
                <td>${req}</td>
                <td>${escapeHtml(s.description || "—")}</td>
              </tr>`;
            })
            .join("")}
        </tbody>
      </table>`
    : '<div class="demo-tool-empty">Tool này không yêu cầu tham số đầu vào.</div>';

  bodyEl.innerHTML = `
    <div class="schema-meta-grid">
      <div><span>Trạng thái demo:</span> <strong>${isEnabled ? "Đang BẬT" : "Đang TẮT"}</strong></div>
      <div><span>Nguồn (source):</span> <strong class="mono">${escapeHtml(tool.source || (tool._origin === "builtin_default" ? "builtin" : "http"))}</strong></div>
      <div><span>Mức quyền (access_level):</span> <strong class="mono">${escapeHtml(tool.access_level || "read")}</strong></div>
      <div><span>Cần duyệt HITL:</span> <strong>${tool.requires_hitl ? "Có" : "Không"}</strong></div>
    </div>
    <div class="schema-section">
      <div class="schema-section-title">Description (Prompt để LLM quyết định chọn tool)</div>
      <div class="schema-desc-box">${escapeHtml(tool.description || "(chưa có mô tả)")}</div>
    </div>
    <div class="schema-section">
      <div class="schema-section-title">Các field đầu vào (input_schema.properties)</div>
      ${paramsTableHtml}
    </div>
    <div class="schema-section">
      <div class="schema-section-title">JSON thực tế gửi kèm trong request lên LLM</div>
      <pre class="schema-json-pre">${escapeHtml(currentModalSchemaJson)}</pre>
    </div>
  `;

  backdrop.classList.add("open");
  modal.classList.add("open");
}

export function closeToolSchemaModal() {
  $("toolSchemaBackdrop")?.classList.remove("open");
  $("toolSchemaModal")?.classList.remove("open");
}

export function copyToolSchemaJson() {
  if (!currentModalSchemaJson) return;
  navigator.clipboard?.writeText(currentModalSchemaJson);
  setStatus("Đã copy JSON Schema gửi lên LLM");
}
