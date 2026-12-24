//- quản lý execution trace inspector, flow pipeline, execution tree, live console sse và usage
import { $, state, getApiKey, getLogsKey, setStatus } from "./state.js";
import { getRoutingStep, getExecutionStep, buildRoutingPanel, buildWaterfallElement } from "./routing.js";

let _selectedTraceData = null;
let _showInvToolDesc = false;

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
  ["traces", "agents", "console", "usage"].forEach((v) => {
    const cap = v.charAt(0).toUpperCase() + v.slice(1);
    $(`subBtn${cap}`).classList.toggle("active", v === view);
    $(`view${cap}`).classList.toggle("active", v === view);
  });
  refreshCurrentLogsView();
}

export function refreshCurrentLogsView() {
  if ($("viewTraces").classList.contains("active")) loadTraces();
  else if ($("viewAgents").classList.contains("active")) renderAgentsInventoryTab();
  else if ($("viewConsole").classList.contains("active")) loadRawLogs();
  else if ($("viewUsage").classList.contains("active")) loadUsage();
}

export function toggleInvToolDesc() {
  _showInvToolDesc = !_showInvToolDesc;
  const btn = $("toggleInvToolDescBtn");
  if (btn) btn.textContent = _showInvToolDesc ? "Ẩn mô tả tool" : "Hiện mô tả tool";
  renderAgentsInventoryTab();
}

export function renderAgentsInventoryTab() {
  const grid = $("agentsInvGrid");
  const countEl = $("agentInvCount");
  const inv = (_selectedTraceData && Array.isArray(_selectedTraceData.agent_inventory))
    ? _selectedTraceData.agent_inventory
    : [];
  if (countEl) countEl.textContent = String(inv.length);
  if (!grid) return;
  if (!inv.length) {
    grid.innerHTML = '<div class="empty-state">Chưa có dữ liệu Agent Inventory cho phiên này. Hãy chọn 1 lượt chat ở tab Execution Trace.</div>';
    return;
  }
  const q = ($("invToolSearch")?.value || "").trim().toLowerCase();
  const filtered = inv.filter((ag) => {
    if (!q) return true;
    const hay = `${ag.id} ${ag.name || ""} ${ag.description || ""} ${(ag.tools || []).map((t) => `${t.name} ${t.description || ""}`).join(" ")}`.toLowerCase();
    return hay.includes(q);
  });
  if (!filtered.length) {
    grid.innerHTML = '<div class="empty-state">Không tìm thấy agent hoặc tool phù hợp.</div>';
    return;
  }
  grid.innerHTML = "";
  for (const ag of filtered) {
    const card = document.createElement("div");
    card.className = "agent-inv-card";
    const head = document.createElement("div");
    head.style.cssText = "display:flex;align-items:center;gap:8px;flex-wrap:wrap;";
    const title = document.createElement("strong");
    title.style.fontSize = "13.5px";
    title.textContent = ag.name || ag.id;
    const idBadge = document.createElement("span");
    idBadge.className = "mini-badge project";
    idBadge.textContent = ag.id;
    const cntBadge = document.createElement("span");
    cntBadge.className = "mini-badge tool";
    cntBadge.style.marginLeft = "auto";
    cntBadge.textContent = `${(ag.tools || []).length} tools`;
    head.append(title, idBadge, cntBadge);
    card.appendChild(head);

    if (ag.description) {
      const desc = document.createElement("div");
      desc.className = "agent-inv-desc";
      desc.textContent = ag.description;
      card.appendChild(desc);
    }

    const tList = document.createElement("div");
    tList.className = "inv-tool-list";
    for (const tool of (ag.tools || [])) {
      const chip = document.createElement("div");
      chip.className = `inv-tool-chip${_showInvToolDesc ? " with-desc" : ""}`;
      const nm = document.createElement("div");
      nm.className = "inv-tool-name";
      nm.textContent = `${tool.name} [${tool.access_level || "read"}]`;
      chip.appendChild(nm);
      if (_showInvToolDesc && tool.description) {
        const td = document.createElement("div");
        td.className = "inv-tool-desc";
        td.textContent = tool.description;
        chip.appendChild(td);
      }
      tList.appendChild(chip);
    }
    card.appendChild(tList);
    grid.appendChild(card);
  }
}

function buildLlmCallsBox(calls) {
  const box = document.createElement("div");
  box.className = "llm-calls-box";
  const head = document.createElement("div");
  head.className = "llm-calls-head";
  const title = document.createElement("div");
  title.style.cssText = "font-weight:700;color:#fcd34d;";
  title.textContent = `Chi tiết từng lượt gọi LLM (${calls.length} lượt):`;
  const actions = document.createElement("div");
  actions.style.cssText = "display:flex;gap:6px;";
  const openBtn = document.createElement("button");
  openBtn.className = "btn btn-sm";
  openBtn.textContent = "Mở tất cả Payload/Response";
  openBtn.onclick = () => box.querySelectorAll("tr.llm-io-row").forEach((r) => (r.style.display = "table-row"));
  const closeBtn = document.createElement("button");
  closeBtn.className = "btn btn-sm";
  closeBtn.textContent = "Thu gọn";
  closeBtn.onclick = () => box.querySelectorAll("tr.llm-io-row").forEach((r) => (r.style.display = "none"));
  actions.append(openBtn, closeBtn);
  head.append(title, actions);
  box.appendChild(head);

  const table = document.createElement("table");
  table.className = "llm-calls-table";
  table.innerHTML = "<thead><tr><th>#</th><th>Caller</th><th>Model</th><th>Mode</th><th>In</th><th>Out</th><th>Cached</th><th>Time</th><th>Payload / Response</th></tr></thead><tbody></tbody>";
  const tbody = table.querySelector("tbody");
  calls.forEach((c, idx) => {
    const cIn = Number(c.input_tokens || 0);
    const cOut = Number(c.output_tokens || 0);
    const cCached = Number(c.cached_tokens || 0);
    const cPct = cIn > 0 ? Math.round((cCached / cIn) * 100) : 0;
    const tr = document.createElement("tr");
    tr.className = "clickable";
    const ioTr = document.createElement("tr");
    ioTr.className = "llm-io-row";
    ioTr.style.display = "none";
    tr.onclick = () => {
      ioTr.style.display = ioTr.style.display === "none" ? "table-row" : "none";
    };

    const outSum = c.output_summary || {};
    const quick = Array.isArray(outSum.tool_calls) && outSum.tool_calls.length
      ? `→ ${outSum.tool_calls.map((t) => t.name || "tool").join(", ")}`
      : (outSum.text ? `→ ${String(outSum.text).slice(0, 42)}${String(outSum.text).length > 42 ? "..." : ""}` : "-");

    const tdVals = [
      [String(c.call_index || idx + 1), ""],
      [c.caller || "-", "color:#93c5fd;font-weight:600;"],
      [c.model || "-", ""],
      [c.mode || "-", "color:var(--muted);"],
      [cIn.toLocaleString(), "color:#34d399;"],
      [cOut.toLocaleString(), "color:#a78bfa;"],
      [`${cCached.toLocaleString()} (${cPct}%)`, "color:#38bdf8;"],
      [`${Number(c.duration_ms || 0)}ms`, "color:var(--muted);"],
    ];
    tdVals.forEach(([txt, style]) => {
      const td = document.createElement("td");
      if (style) td.style.cssText = style;
      td.textContent = txt;
      tr.appendChild(td);
    });
    const tdQuick = document.createElement("td");
    tdQuick.innerHTML = '<span style="color:#60a5fa;text-decoration:underline;margin-right:6px;">Chi tiết</span><span class="q"></span>';
    tdQuick.querySelector(".q").textContent = quick;
    tr.appendChild(tdQuick);

    const ioTd = document.createElement("td");
    ioTd.colSpan = 9;
    ioTd.style.padding = "8px";
    const grid = document.createElement("div");
    grid.className = "llm-io-grid";
    [["Payload gửi lên LLM", c.input_summary || {}, "#34d399"], ["Response trả về từ LLM", outSum, "#a78bfa"]].forEach(([lbl, obj, color]) => {
      const col = document.createElement("div");
      const lb = document.createElement("div");
      lb.className = "io-label";
      lb.style.color = color;
      lb.textContent = lbl;
      const pre = document.createElement("pre");
      pre.style.maxHeight = "240px";
      pre.textContent = JSON.stringify(obj, null, 2);
      col.append(lb, pre);
      grid.appendChild(col);
    });
    ioTd.appendChild(grid);
    ioTr.appendChild(ioTd);
    tbody.append(tr, ioTr);
  });
  box.appendChild(table);
  return box;
}

/* LỌC SESSION & ACTION BAR */
function updateSessionFilterUI() {
  const sid = state.traceSessionFilter;
  const banner = $("sessionFilterBanner");
  const clearBtn = $("clearSessionFilterBtn");
  const label = $("activeFilterSid");
  if (sid) {
    banner.style.display = "flex";
    clearBtn.style.display = "inline-flex";
    label.textContent = sid;
  } else {
    banner.style.display = "none";
    clearBtn.style.display = "none";
    label.textContent = "";
  }
}

export function applySessionFilter() {
  state.traceSessionFilter = $("sessionIdFilter").value.trim();
  updateSessionFilterUI();
  refreshCurrentLogsView();
}

export function filterBySessionId(sid) {
  $("sessionIdFilter").value = sid || "";
  applySessionFilter();
}

export function clearSessionFilter() {
  state.traceSessionFilter = "";
  $("sessionIdFilter").value = "";
  updateSessionFilterUI();
  refreshCurrentLogsView();
}

export function copySelectedTrace() {
  if (!_selectedTraceData) {
    setStatus("Chưa chọn trace nào để copy");
    return;
  }
  navigator.clipboard?.writeText(JSON.stringify(_selectedTraceData, null, 2));
  setStatus(`Đã copy JSON của trace ${_selectedTraceData.trace_id}`);
}

export async function clearAllLogs() {
  const key = getLogsKey();
  if (!key) {
    setStatus("Cần LOGS_API_KEY để xóa logs");
    return;
  }
  try {
    const res = await fetch("/api/logs", {
      method: "DELETE",
      headers: { "x-logs-api-key": key },
    });
    if (!res.ok) {
      setStatus(`Xóa logs thất bại (${res.status})`);
      return;
    }
    state.allTraces = [];
    state.consoleEntries = [];
    state.selectedTraceId = null;
    _selectedTraceData = null;
    updateTraceKPIs([]);
    renderTraceList();
    renderConsoleLogs();
    $("traceDetailPane").innerHTML = '<div class="empty-state" style="margin:auto;"><h4>Đã xóa sạch logs</h4><p>Gửi tin nhắn mới ở tab Chat để ghi trace.</p></div>';
    setStatus("Đã xóa toàn bộ traces & logs");
  } catch (err) {
    setStatus(`Lỗi xóa logs: ${err}`);
  }
}

/* LOGS: TRACES */
export function setTraceFilter(mode) {
  state.traceFilter = mode;
  $("fltAll").classList.toggle("active", mode === "all");
  $("fltWarn").classList.toggle("active", mode === "warnings");
  $("fltErr").classList.toggle("active", mode === "err");
  $("fltTools").classList.toggle("active", mode === "tools");
  $("fltHandoff").classList.toggle("active", mode === "handoff");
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
  if (state.traceSessionFilter) params.set("session_id", state.traceSessionFilter);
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
    if (state.selectedTraceId && state.allTraces.some((x) => x.trace_id === state.selectedTraceId)) {
      showTraceDetail(state.selectedTraceId);
    } else if (state.allTraces.length) {
      showTraceDetail(state.allTraces[0].trace_id);
    }
  } catch (err) {
    listEl.innerHTML = `<div style="padding:14px;color:#fca5a5;font-size:12px;">Lỗi tải traces: ${err}</div>`;
  }
}

export function updateTraceKPIs(traces) {
  const total = traces.length;
  const ok = traces.filter((t) => t.status === "completed").length;
  const avgLat = total ? traces.reduce((a, t) => a + Number(t.latency_ms || 0), 0) / total : 0;
  const tok = traces.reduce((a, t) => a + Number(t.total_tokens || 0), 0);
  const handoffs = traces.filter((t) => Number(t.handoff_count || 0) > 0).length;
  const warns = traces.filter((t) => t.has_warning || t.status !== "completed" || t.error).length;
  $("kpiTotal").textContent = String(total);
  $("kpiOk").textContent = total ? `${Math.round((ok / total) * 100)}%` : "0%";
  $("kpiLat").textContent = `${Math.round(avgLat)} ms`;
  $("kpiTok").textContent = tok.toLocaleString("en-US");
  $("kpiHandoff").textContent = String(handoffs);
  $("kpiWarn").textContent = String(warns);
}

function _isTraceHasWarning(t) {
  return Boolean(t.has_warning || t.status !== "completed" || t.error);
}

export function renderTraceList() {
  const listEl = $("traceList");
  const q = $("traceSearch").value.trim().toLowerCase();
  const filtered = state.allTraces.filter((t) => {
    if (state.traceFilter === "warnings" && !_isTraceHasWarning(t)) return false;
    if (state.traceFilter === "err" && t.status === "completed") return false;
    if (state.traceFilter === "tools" && Number(t.tool_calls_count || 0) <= 0) return false;
    if (state.traceFilter === "handoff" && Number(t.handoff_count || 0) <= 0) return false;
    if (q) {
      const hay = `${t.trace_id} ${t.session_id || ""} ${t.agent_id || ""} ${t.user_message || ""} ${t.mode || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  if (!filtered.length) {
    listEl.innerHTML = '<div style="padding:14px;color:var(--muted);font-size:12px;">Không có lượt chat phù hợp.</div>';
    return;
  }
  listEl.innerHTML = "";
  for (const item of filtered) {
    const row = document.createElement("div");
    row.className = `trace-row${item.trace_id === state.selectedTraceId ? " selected" : ""}`;

    const top = document.createElement("div");
    top.className = "trace-row-top";
    const sid = document.createElement("span");
    sid.className = "trace-sid";
    sid.textContent = (item.session_id || item.trace_id).slice(0, 20);
    const dur = document.createElement("span");
    dur.className = "trace-dur";
    dur.textContent = `${Math.round(Number(item.latency_ms || 0))}ms`;
    top.append(sid, dur);

    const msg = document.createElement("div");
    msg.className = "trace-row-msg";
    msg.textContent = item.user_message || "(không có nội dung)";

    const badges = document.createElement("div");
    badges.className = "trace-row-badges";
    const prj = document.createElement("span");
    prj.className = "mini-badge project";
    prj.textContent = item.project_code;
    const tnt = document.createElement("span");
    tnt.className = "mini-badge tenant";
    tnt.textContent = item.tenant_id;
    badges.append(prj, tnt);

    const totTok = Number(item.total_tokens || 0);
    if (totTok > 0) {
      const tb = document.createElement("span");
      tb.className = "mini-badge tok";
      const inT = Number(item.prompt_tokens || 0);
      const outT = Number(item.completion_tokens || 0);
      const cT = Number(item.cached_tokens || 0);
      tb.textContent = inT || outT ? `In:${inT} Out:${outT} C:${cT}` : `${totTok}t`;
      badges.appendChild(tb);
    }
    if (Number(item.handoff_count || 0) > 0) {
      const hb = document.createElement("span");
      hb.className = "mini-badge handoff";
      hb.textContent = `${item.handoff_count} handoff`;
      badges.appendChild(hb);
    }
    if (Number(item.tool_calls_count || 0) > 0) {
      const tlb = document.createElement("span");
      tlb.className = "mini-badge tool";
      tlb.textContent = `${item.tool_calls_count} tool`;
      badges.appendChild(tlb);
    }
    if (item.status !== "completed" || item.error) {
      const eb = document.createElement("span");
      eb.className = "mini-badge err";
      eb.textContent = item.status === "forbidden" ? "403" : "Lỗi";
      badges.appendChild(eb);
    } else if (item.has_warning) {
      const wb = document.createElement("span");
      wb.className = "mini-badge warn";
      wb.textContent = "Cảnh báo";
      badges.appendChild(wb);
    }

    const filterBtn = document.createElement("button");
    filterBtn.className = "btn btn-sm";
    filterBtn.style.cssText = "margin-left:auto;padding:1px 6px;font-size:10.5px;";
    filterBtn.textContent = "Lọc";
    filterBtn.title = "Chỉ xem lượt chat của session này";
    filterBtn.onclick = (ev) => {
      ev.stopPropagation();
      filterBySessionId(item.session_id);
    };
    badges.appendChild(filterBtn);

    row.append(top, msg, badges);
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
    _selectedTraceData = data;
    renderTraceDetailPane(data);
  } catch (err) {
    pane.innerHTML = `<div style="color:#fca5a5;">Lỗi tải chi tiết trace: ${err}</div>`;
  }
}

/* DỰNG FLOW PIPELINE GIỐNG AGENT_BRAIN */
function buildFlowPipeline(data) {
  const wrap = document.createElement("div");
  wrap.className = "flow-pipeline";
  const routingStep = getRoutingStep(data.steps);
  const execStep = getExecutionStep(data.steps);
  const em = (execStep && execStep.metadata) || {};
  const rm = (routingStep && routingStep.metadata) || {};
  const handoffs = Array.isArray(em.handoffs) ? em.handoffs : [];

  const nodes = [];
  nodes.push({ label: "User", cls: "" });
  if (rm.intent) nodes.push({ label: `Intent: ${rm.intent}`, cls: "" });
  if (em.graph_mode === "virtual_team") nodes.push({ label: "Supervisor", cls: "purple" });
  else if (data.agent_id) nodes.push({ label: data.agent_id, cls: "" });

  for (const h of handoffs) {
    const hCls = h.status === "error" || h.status === "denied" ? "err" : (h.status === "pending_approval" ? "warn" : "purple");
    nodes.push({ label: `→ ${h.to_agent} (${h.status})`, cls: hCls });
    if (Array.isArray(h.selected_tools) && h.selected_tools.length) {
      nodes.push({ label: `Tool: ${h.selected_tools.join(", ")}`, cls: "" });
    }
  }
  if (data.status === "completed") nodes.push({ label: "Final Reply", cls: "ok" });
  else nodes.push({ label: data.status || "error", cls: "err" });

  nodes.forEach((n, idx) => {
    if (idx > 0) {
      const arr = document.createElement("span");
      arr.className = "flow-arrow";
      arr.textContent = "➜";
      wrap.appendChild(arr);
    }
    const chip = document.createElement("span");
    chip.className = `flow-node ${n.cls}`;
    chip.textContent = n.label;
    wrap.appendChild(chip);
  });
  return wrap;
}

/* DỰNG EXECUTION TREE (COLLAPSIBLE CARDS) */
function buildExecutionTree(data) {
  const list = document.createElement("div");
  list.className = "tree-list";
  const steps = Array.isArray(data.steps) ? data.steps : [];

  for (const step of steps) {
    const card = document.createElement("div");
    const isErr = step.status === "error" || step.status === "blocked";
    const meta = step.metadata || {};
    const handoffs = Array.isArray(meta.handoffs) ? meta.handoffs : [];
    const hasWarn = Boolean(meta.pending_approval_id || handoffs.some((h) => h.status === "pending_approval" || h.status === "denied"));
    card.className = `step-card${isErr ? " is-err" : (hasWarn ? " is-warn" : (step.name === "llm_invoke" || step.name === "llm_stream" ? " is-ok" : ""))}`;

    const head = document.createElement("div");
    head.className = "step-header";
    head.onclick = () => card.classList.toggle("collapsed");

    const left = document.createElement("div");
    left.className = "step-header-left";
    const badge = document.createElement("span");
    badge.className = `badge ${step.status || ""}`;
    badge.textContent = step.status || "step";
    const title = document.createElement("span");
    title.className = "step-title";
    title.textContent = step.display_name || step.name;
    const sub = document.createElement("span");
    sub.className = "step-sub";
    sub.textContent = step.name;
    left.append(badge, title, sub);

    const right = document.createElement("div");
    right.className = "step-header-right";
    const dur = document.createElement("span");
    dur.className = "step-dur";
    dur.textContent = `${Number(step.latency_ms || 0).toFixed(1)} ms`;
    const chev = document.createElement("span");
    chev.className = "step-chevron";
    chev.textContent = "▼";
    right.append(dur, chev);

    head.append(left, right);
    card.appendChild(head);

    const body = document.createElement("div");
    body.className = "step-body";
    if (step.description) {
      const desc = document.createElement("div");
      desc.className = "wf-desc";
      desc.textContent = step.description;
      body.appendChild(desc);
    }

    if (handoffs.length) {
      const children = document.createElement("div");
      children.className = "tree-children";
      for (const h of handoffs) {
        const hBox = document.createElement("div");
        const hCls = h.status === "error" || h.status === "denied" ? "err" : (h.status === "pending_approval" ? "warn" : "");
        hBox.className = `handoff-row ${hCls}`;
        const toolsStr = Array.isArray(h.selected_tools) && h.selected_tools.length ? ` | tools=[${h.selected_tools.join(", ")}]` : "";
        const errStr = h.error ? `\nerror: ${h.error}` : "";
        hBox.textContent = `↪ ${h.from_agent || "supervisor"} → ${h.to_agent || "?"} [${h.status || "?"}]${toolsStr}${errStr}`;
        children.appendChild(hBox);
      }
      body.appendChild(children);
    }

    const cleanMeta = Object.fromEntries(Object.entries(meta).filter(([k]) => k !== "handoffs"));
    if (Object.keys(cleanMeta).length) {
      const pre = document.createElement("pre");
      pre.style.maxHeight = "260px";
      pre.textContent = JSON.stringify(cleanMeta, null, 2);
      body.appendChild(pre);
    }

    card.appendChild(body);
    list.appendChild(card);
  }
  return list;
}

export function setTraceViewMode(mode) {
  state.traceViewMode = mode;
  if (_selectedTraceData) renderTraceDetailPane(_selectedTraceData);
}

export function toggleAllTraceSteps(collapse) {
  document.querySelectorAll("#traceDetailPane .step-card").forEach((el) => {
    el.classList.toggle("collapsed", !!collapse);
  });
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
  h3.textContent = data.agent_id || data.trace_id;
  const prjBadge = document.createElement("span");
  prjBadge.className = "mini-badge project";
  prjBadge.textContent = data.project_code;
  const tntBadge = document.createElement("span");
  tntBadge.className = "mini-badge tenant";
  tntBadge.textContent = data.tenant_id;
  const copyBtn = document.createElement("button");
  copyBtn.className = "btn btn-sm";
  copyBtn.style.marginLeft = "auto";
  copyBtn.textContent = "Copy JSON";
  copyBtn.onclick = () => {
    navigator.clipboard?.writeText(JSON.stringify(data, null, 2));
    copyBtn.textContent = "Đã copy";
    setTimeout(() => (copyBtn.textContent = "Copy JSON"), 1200);
  };
  titleRow.append(badge, h3, prjBadge, tntBadge, copyBtn);

  const inT = Number(data.prompt_tokens || 0);
  const outT = Number(data.completion_tokens || 0);
  const cT = Number(data.cached_tokens || 0);
  const cPct = inT > 0 ? Math.round((cT / inT) * 100) : 0;

  const kv = document.createElement("div");
  kv.className = "meta-pills";
  [
    ["Trace", data.trace_id],
    ["Session", data.session_id || "—"],
    ["Channel", data.channel || "—"],
    ["Model", data.model ? `${data.model} (${data.tier_name || "-"})` : "—"],
    ["Latency", `${Number(data.latency_ms || 0).toFixed(1)} ms`],
    ["Tokens", `${Number(data.total_tokens || 0).toLocaleString()} (in ${inT} / out ${outT} / cache ${cT} [${cPct}%])`],
    ["LLM Calls", data.llm_calls || 0],
  ].forEach(([k, v]) => {
    const el = document.createElement("div");
    el.className = "meta-pill";
    el.innerHTML = `<span>${k}:</span><strong></strong>`;
    el.querySelector("strong").textContent = String(v);
    kv.appendChild(el);
  });
  header.append(titleRow, kv);
  const llmCalls = Array.isArray(data.llm_calls_detail) ? data.llm_calls_detail : [];
  if (llmCalls.length) {
    header.appendChild(buildLlmCallsBox(llmCalls));
  }
  const invCount = $("agentInvCount");
  if (invCount) invCount.textContent = String((data.agent_inventory || []).length);
  pane.appendChild(header);

  pane.appendChild(buildFlowPipeline(data));

  const tabs = document.createElement("div");
  tabs.className = "detail-tabs";
  [
    ["timeline", `Execution Trace (${(data.steps || []).length})`],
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
    const controls = document.createElement("div");
    controls.className = "trace-controls";
    const seg = document.createElement("div");
    seg.className = "segmented";
    [["tree", "Execution Tree (Gộp Span)"], ["raw", "Raw Steps"]].forEach(([mode, label]) => {
      const sb = document.createElement("button");
      sb.className = `seg-btn${state.traceViewMode === mode ? " active" : ""}`;
      sb.textContent = label;
      sb.onclick = () => setTraceViewMode(mode);
      seg.appendChild(sb);
    });
    const expWrap = document.createElement("div");
    expWrap.style.cssText = "display:flex;gap:6px;";
    if (state.traceViewMode === "tree") {
      const openAll = document.createElement("button");
      openAll.className = "btn btn-sm";
      openAll.textContent = "Mở rộng tất cả";
      openAll.onclick = () => toggleAllTraceSteps(false);
      const closeAll = document.createElement("button");
      closeAll.className = "btn btn-sm";
      closeAll.textContent = "Thu gọn tất cả";
      closeAll.onclick = () => toggleAllTraceSteps(true);
      expWrap.append(openAll, closeAll);
    }
    controls.append(seg, expWrap);
    pane.appendChild(controls);

    const routingStep = getRoutingStep(data.steps);
    if (routingStep) pane.appendChild(buildRoutingPanel(routingStep));

    if (state.traceViewMode === "tree") pane.appendChild(buildExecutionTree(data));
    else pane.appendChild(buildWaterfallElement(data.steps || [], data.latency_ms));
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
  const params = new URLSearchParams({ limit: "300" });
  if (state.traceSessionFilter) params.set("session_id", state.traceSessionFilter);
  const res = await fetch(`/api/logs/raw?${params.toString()}`, { headers: { "x-logs-api-key": key } });
  if (!res.ok) return;
  state.consoleEntries = await res.json();
  renderConsoleLogs();
}

export function clearConsoleLogs() {
  state.consoleEntries = [];
  renderConsoleLogs();
}

export function toggleConsoleAutoScroll() {
  state.consoleAutoScroll = !state.consoleAutoScroll;
  const btn = $("autoScrollBtn");
  if (btn) {
    btn.classList.toggle("active", state.consoleAutoScroll);
    btn.textContent = state.consoleAutoScroll ? "Tự động cuộn: BẬT" : "Tự động cuộn: TẮT";
  }
  if (state.consoleAutoScroll) scrollConsoleBottom();
}

export function scrollConsoleBottom() {
  const body = $("rawLogs");
  if (body) body.scrollTop = body.scrollHeight;
}

export function formatLocalTimestamp(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso).replace("T", " ").slice(0, 19);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

export function renderConsoleLogs() {
  const body = $("rawLogs");
  const minLvl = $("logLevelFilter").value;
  const minRank = minLvl === "ALL" ? 0 : (LEVEL_RANK[minLvl] || 0);
  const q = $("logSearch").value.trim().toLowerCase();
  const sidFilter = state.traceSessionFilter.toLowerCase();
  body.innerHTML = "";
  const rows = state.consoleEntries.filter((r) => {
    if ((LEVEL_RANK[r.level] || 0) < minRank) return false;
    const hay = `${r.logger} ${r.message}`.toLowerCase();
    if (sidFilter && !hay.includes(sidFilter)) return false;
    if (q && !hay.includes(q)) return false;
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
    else if (msgText.includes("[handoff") || msgText.includes("[supervisor")) tagCls = " tag-handoff";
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
  if (state.consoleAutoScroll) scrollConsoleBottom();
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
