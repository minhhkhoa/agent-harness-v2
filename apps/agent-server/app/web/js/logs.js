//- quản lý tab logs, danh sách trace, console sse live và báo cáo usage
import { $, state, getApiKey, getLogsKey, setStatus } from "./state.js";
import { getRoutingStep, buildRoutingPanel, buildWaterfallElement } from "./routing.js";

export function switchTab(name, focusTraceId) {
  const isLogs = name === "logs";
  $("tabBtnChat").classList.toggle("active", !isLogs);
  $("tabBtnLogs").classList.toggle("active", isLogs);
  $("panelChat").classList.toggle("active", !isLogs);
  $("panelLogs").classList.toggle("active", isLogs);
  if (isLogs) {
    $("logsDot").classList.remove("show", "err");
    if (focusTraceId) {
      state.selectedTraceId = focusTraceId;
      switchLogsView("traces");
    } else {
      refreshCurrentLogsView();
    }
  }
}

export function switchLogsView(view) {
  ["traces", "console", "usage"].forEach((v) => {
    const cap = v.charAt(0).toUpperCase() + v.slice(1);
    $(`subBtn${cap}`).classList.toggle("active", v === view);
    $(`view${cap}`).classList.toggle("active", v === view);
  });
  refreshCurrentLogsView();
}

export function refreshCurrentLogsView() {
  if ($("viewTraces").classList.contains("active")) loadTraces();
  else if ($("viewConsole").classList.contains("active")) loadRawLogs();
  else if ($("viewUsage").classList.contains("active")) loadUsage();
}


/* LOGS: TRACES */
export function setTraceFilter(mode) {
  state.traceFilter = mode;
  $("fltAll").classList.toggle("active", mode === "all");
  $("fltOk").classList.toggle("active", mode === "ok");
  $("fltErr").classList.toggle("active", mode === "err");
  renderTraceList();
}

export async function loadTraces() {
  const key = getLogsKey();
  const listEl = $("traceList");
  if (!key) {
    listEl.innerHTML = '<div style="padding:14px;color:var(--muted);font-size:12px;">Nhập LOGS_API_KEY ở sidebar để tải traces.</div>';
    return;
  }
  const params = new URLSearchParams({ limit: "100" });
  const p = $("projectCode").value.trim();
  const t = $("tenantId").value.trim();
  if (p) params.set("project_code", p);
  if (t && t !== "all") params.set("tenant_id", t);
  try {
    const res = await fetch(`/api/logs/traces?${params.toString()}`, {
      headers: { "x-logs-api-key": key },
    });
    if (!res.ok) {
      listEl.innerHTML = `<div style="padding:14px;color:#fca5a5;font-size:12px;">Lỗi ${res.status}: ${await res.text()}</div>`;
      return;
    }
    state.allTraces = await res.json();
    updateTraceKPIs(state.allTraces);
    renderTraceList();
    if (state.selectedTraceId) showTraceDetail(state.selectedTraceId);
    else if (state.allTraces.length) showTraceDetail(state.allTraces[0].trace_id);
  } catch (err) {
    listEl.innerHTML = `<div style="padding:14px;color:#fca5a5;font-size:12px;">Lỗi tải traces: ${err}</div>`;
  }
}

export function updateTraceKPIs(traces) {
  const total = traces.length;
  const ok = traces.filter((t) => t.status === "completed").length;
  const avgLat = total ? traces.reduce((a, t) => a + Number(t.latency_ms || 0), 0) / total : 0;
  const tok = traces.reduce((a, t) => a + Number(t.total_tokens || 0), 0);
  $("kpiTotal").textContent = String(total);
  $("kpiOk").textContent = total ? `${Math.round((ok / total) * 100)}%` : "0%";
  $("kpiLat").textContent = `${Math.round(avgLat)} ms`;
  $("kpiTok").textContent = tok.toLocaleString("en-US");
}

export function renderTraceList() {
  const listEl = $("traceList");
  const q = $("traceSearch").value.trim().toLowerCase();
  const filtered = state.allTraces.filter((t) => {
    if (state.traceFilter === "ok" && t.status !== "completed") return false;
    if (state.traceFilter === "err" && t.status === "completed") return false;
    if (q) {
      const hay = `${t.trace_id} ${t.agent_id || ""} ${t.user_message || ""} ${t.mode || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  if (!filtered.length) {
    listEl.innerHTML = '<div style="padding:14px;color:var(--muted);font-size:12px;">Không có trace phù hợp.</div>';
    return;
  }
  listEl.innerHTML = "";
  for (const item of filtered) {
    const row = document.createElement("div");
    row.className = `trace-row${item.trace_id === state.selectedTraceId ? " selected" : ""}`;
    const top = document.createElement("div");
    top.className = "trace-row-top";
    const badge = document.createElement("span");
    badge.className = `badge ${item.status || ""}`;
    badge.textContent = item.status || "unknown";
    const mode = document.createElement("span");
    mode.className = "badge";
    mode.textContent = item.mode || "sync";
    const id = document.createElement("span");
    id.className = "mono";
    id.style.color = "var(--text-2)";
    id.textContent = item.trace_id.slice(0, 8);
    top.append(badge, mode, id);

    const msg = document.createElement("div");
    msg.className = "trace-row-msg";
    msg.textContent = item.user_message || "(không có nội dung)";

    const bottom = document.createElement("div");
    bottom.className = "trace-row-bottom";
    const left = document.createElement("span");
    left.textContent = `${item.agent_id || "-"} · ${item.tenant_id}`;
    const right = document.createElement("span");
    right.className = "right";
    right.textContent = `${Math.round(Number(item.latency_ms || 0))}ms · ${item.total_tokens || 0}t`;
    bottom.append(left, right);

    row.append(top, msg, bottom);
    row.onclick = () => showTraceDetail(item.trace_id);
    listEl.appendChild(row);
  }
}

export async function showTraceDetail(traceId) {
  state.selectedTraceId = traceId;
  renderTraceList();
  const pane = $("traceDetailPane");
  try {
    const res = await fetch(`/api/logs/traces/${encodeURIComponent(traceId)}`, {
      headers: { "x-logs-api-key": getLogsKey() },
    });
    if (!res.ok) return;
    const data = await res.json();
    renderTraceDetailPane(data);
  } catch (err) {
    pane.innerHTML = `<div style="color:#fca5a5;">Lỗi tải chi tiết trace: ${err}</div>`;
  }
}

export function renderTraceDetailPane(data) {
  const pane = $("traceDetailPane");
  pane.innerHTML = "";

  const header = document.createElement("div");
  header.className = "detail-header";
  const titleRow = document.createElement("div");
  titleRow.className = "detail-title-row";
  const badge = document.createElement("span");
  badge.className = `badge ${data.status || ""}`;
  badge.textContent = data.status || "unknown";
  const h3 = document.createElement("h3");
  h3.textContent = data.trace_id;
  const copyBtn = document.createElement("button");
  copyBtn.className = "btn btn-sm";
  copyBtn.style.marginLeft = "auto";
  copyBtn.textContent = "Copy JSON";
  copyBtn.onclick = () => {
    navigator.clipboard?.writeText(JSON.stringify(data, null, 2));
    copyBtn.textContent = "Đã copy";
    setTimeout(() => (copyBtn.textContent = "Copy JSON"), 1200);
  };
  titleRow.append(badge, h3, copyBtn);

  const kv = document.createElement("div");
  kv.className = "kv-row";
  [
    ["Project/Tenant", `${data.project_code} / ${data.tenant_id}`],
    ["Session", data.session_id || "—"],
    ["Agent", data.agent_id || "—"],
    ["Model", data.model ? `${data.model} (${data.tier_name || "-"})` : "—"],
    ["Latency", `${Number(data.latency_ms || 0).toFixed(1)} ms`],
    ["Tokens", data.total_tokens ?? 0],
  ].forEach(([k, v]) => {
    const el = document.createElement("div");
    el.innerHTML = `<span>${k}: </span><strong class="mono"></strong>`;
    el.querySelector("strong").textContent = String(v);
    kv.appendChild(el);
  });
  header.append(titleRow, kv);
  pane.appendChild(header);

  const tabs = document.createElement("div");
  tabs.className = "detail-tabs";
  [
    ["timeline", `Timeline (${(data.steps || []).length})`],
    ["io", "Input / Output"],
    ["json", "Raw JSON"],
  ].forEach(([key, label]) => {
    const b = document.createElement("button");
    b.className = `sub-tab${state.detailTab === key ? " active" : ""}`;
    b.textContent = label;
    b.onclick = () => {
      state.detailTab = key;
      renderTraceDetailPane(data);
    };
    tabs.appendChild(b);
  });
  pane.appendChild(tabs);

  if (state.detailTab === "timeline") {
    const routingStep = getRoutingStep(data.steps);
    if (routingStep) {
      pane.appendChild(buildRoutingPanel(routingStep));
    }
    pane.appendChild(buildWaterfallElement(data.steps || [], data.latency_ms));
  } else if (state.detailTab === "io") {
    const inCard = document.createElement("div");
    inCard.className = "io-card";
    inCard.innerHTML = '<div class="io-label">User Input</div>';
    const inPre = document.createElement("pre");
    inPre.textContent = data.user_message || "(trống)";
    inCard.appendChild(inPre);

    const outCard = document.createElement("div");
    outCard.className = "io-card";
    outCard.innerHTML = '<div class="io-label">Assistant Reply</div>';
    const outPre = document.createElement("pre");
    outPre.textContent = data.error ? `[ERROR] ${data.error}` : (data.reply_preview || "(trống)");
    outCard.appendChild(outPre);
    pane.append(inCard, outCard);
  } else {
    const pre = document.createElement("pre");
    pre.textContent = JSON.stringify(data, null, 2);
    pane.appendChild(pre);
  }
}


/* LOGS: CONSOLE */
const LEVEL_RANK = { DEBUG: 10, INFO: 20, WARNING: 30, ERROR: 40, CRITICAL: 50 };

export async function loadRawLogs() {
  const key = getLogsKey();
  if (!key) return;
  const res = await fetch("/api/logs/raw?limit=250", { headers: { "x-logs-api-key": key } });
  if (!res.ok) return;
  state.consoleEntries = await res.json();
  renderConsoleLogs();
}

export function clearConsoleLogs() {
  state.consoleEntries = [];
  renderConsoleLogs();
}

export function formatLocalTimestamp(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) {
    return String(iso).replace("T", " ").slice(0, 19);
  }
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function renderConsoleLogs() {
  const body = $("rawLogs");
  const minLvl = $("logLevelFilter").value;
  const minRank = minLvl === "ALL" ? 0 : (LEVEL_RANK[minLvl] || 0);
  const q = $("logSearch").value.trim().toLowerCase();
  body.innerHTML = "";
  const rows = state.consoleEntries.filter((r) => {
    if ((LEVEL_RANK[r.level] || 0) < minRank) return false;
    if (q && !`${r.logger} ${r.message}`.toLowerCase().includes(q)) return false;
    return true;
  });
  if (!rows.length) {
    body.innerHTML = '<div style="color:var(--muted);padding:12px;">Chưa có log phù hợp.</div>';
    return;
  }
  for (const r of rows) {
    const line = document.createElement("div");
    const msgText = String(r.message || "");
    let tagCls = "";
    if (msgText.includes("[intent_routing]")) tagCls = " tag-routing";
    else if (msgText.includes("[llm_usage]")) tagCls = " tag-usage";
    line.className = `log-line ${r.level || "INFO"}${tagCls}`;
    const ts = document.createElement("span");
    ts.className = "ts";
    ts.textContent = formatLocalTimestamp(r.timestamp);
    const lvl = document.createElement("span");
    lvl.className = "lvl";
    lvl.textContent = r.level || "INFO";
    const lg = document.createElement("span");
    lg.className = "lg";
    lg.title = r.logger || "";
    lg.textContent = r.logger || "";
    const msg = document.createElement("span");
    msg.className = "msg";
    msg.textContent = r.message || "";
    line.append(ts, lvl, lg, msg);
    body.appendChild(line);
  }
  body.scrollTop = body.scrollHeight;
}

export function toggleLogStream() {
  const btn = $("streamLogBtn");
  if (state.logEventSource) {
    state.logEventSource.close();
    state.logEventSource = null;
    btn.textContent = "Bật SSE Live";
    return;
  }
  state.logEventSource = new EventSource(`/api/logs/stream?token=${encodeURIComponent(getLogsKey())}`);
  state.logEventSource.addEventListener("log", (ev) => {
    state.consoleEntries.push(JSON.parse(ev.data));
    if (state.consoleEntries.length > 500) state.consoleEntries.shift();
    renderConsoleLogs();
  });
  state.logEventSource.onerror = () => setStatus("SSE Log mất kết nối hoặc sai LOGS_API_KEY");
  btn.textContent = "Tắt SSE Live";
}


/* LOGS: USAGE */
export function buildBreakdownCard(title, obj) {
  const card = document.createElement("div");
  card.className = "breakdown-card";
  const h4 = document.createElement("h4");
  h4.textContent = title;
  card.appendChild(h4);
  const entries = Object.entries(obj || {});
  if (!entries.length) {
    const empty = document.createElement("div");
    empty.style.cssText = "color:var(--muted);font-size:12px;";
    empty.textContent = "Chưa có dữ liệu.";
    card.appendChild(empty);
    return card;
  }
  const maxVal = Math.max(...entries.map(([, v]) => Number(typeof v === "object" ? v.total_tokens : v) || 0), 1);
  for (const [name, raw] of entries) {
    const val = Number(typeof raw === "object" ? raw.total_tokens : raw) || 0;
    const row = document.createElement("div");
    row.className = "bd-row";
    const nm = document.createElement("span");
    nm.className = "name";
    nm.title = name;
    nm.textContent = name;
    const bar = document.createElement("div");
    bar.className = "bar";
    const fill = document.createElement("span");
    fill.style.width = `${Math.max(2, (val / maxVal) * 100).toFixed(1)}%`;
    bar.appendChild(fill);
    const num = document.createElement("span");
    num.textContent = val.toLocaleString("en-US");
    row.append(nm, bar, num);
    card.appendChild(row);
  }
  return card;
}

export async function loadUsage() {
  const project = $("projectCode").value.trim();
  const tenant = $("usageScope").value === "all" ? "all" : ($("tenantId").value.trim() || "default");
  const month = $("usageMonth").value.trim();
  const params = new URLSearchParams({ project_code: project, tenant_id: tenant });
  if (month) params.set("month", month);
  const out = $("usageOutput");
  try {
    const res = await fetch(`/api/agent/usage?${params.toString()}`, {
      headers: { Authorization: `Bearer ${getApiKey()}` },
    });
    const data = await res.json();
    if (!res.ok) {
      out.innerHTML = `<div style="color:#fca5a5;">Lỗi ${res.status}: ${data.message || JSON.stringify(data)}</div>`;
      return;
    }
    out.innerHTML = "";
    const kpis = document.createElement("div");
    kpis.className = "kpi-strip";
    kpis.style.padding = "0";
    kpis.style.borderBottom = "0";
    [
      ["Tổng Tokens", data.total_tokens],
      ["Prompt Tokens", data.prompt_tokens],
      ["Cached Tokens", data.cached_tokens],
      ["Completion Tokens", data.completion_tokens],
      ["LLM Calls", data.llm_calls],
    ].forEach(([label, val]) => {
      const card = document.createElement("div");
      card.className = "kpi-card";
      card.innerHTML = `<div class="kpi-label">${label}</div><div class="kpi-val">${Number(val ?? 0).toLocaleString("en-US")}</div>`;
      kpis.appendChild(card);
    });
    const grid = document.createElement("div");
    grid.className = "usage-grid";
    grid.style.marginTop = "12px";
    grid.append(
      buildBreakdownCard("Theo Model (tokens)", data.model_breakdown),
      buildBreakdownCard("Theo Feature / Agent", data.feature_breakdown),
      buildBreakdownCard("Theo Tenant", data.tenant_breakdown)
    );
    out.append(kpis, grid);
  } catch (err) {
    out.innerHTML = `<div style="color:#fca5a5;">Lỗi tải usage: ${err}</div>`;
  }
}
