//- render waterfall timeline, chip intent routing và panel phân tích lọc tool
/* render waterfall steps dùng chung cho cả Chat (mini) và Tab Logs (chi tiết) */
export function buildWaterfallElement(steps, totalTraceMs) {
  const container = document.createElement("div");
  container.className = "waterfall";
  if (!Array.isArray(steps) || !steps.length) {
    const empty = document.createElement("div");
    empty.style.cssText = "color:var(--muted);font-size:12px;";
    empty.textContent = "Chưa có step nào được ghi nhận.";
    container.appendChild(empty);
    return container;
  }
  const sumMs = steps.reduce((acc, s) => acc + Number(s.latency_ms || 0), 0);
  const denom = Math.max(Number(totalTraceMs || 0), sumMs, 1);

  for (const step of steps) {
    const row = document.createElement("div");
    row.className = "wf-row";
    const head = document.createElement("div");
    head.className = "wf-head";

    const nameWrap = document.createElement("div");
    nameWrap.className = "wf-name";
    const badge = document.createElement("span");
    badge.className = `badge ${step.status || ""}`;
    badge.textContent = step.status || "step";
    const title = document.createElement("strong");
    title.textContent = step.display_name || step.name || "step";
    nameWrap.append(badge, title);

    const track = document.createElement("div");
    track.className = "wf-bar-track";
    const fill = document.createElement("div");
    fill.className = `wf-bar-fill ${step.status || ""}`;
    const pct = Math.min(100, Math.max(3, (Number(step.latency_ms || 0) / denom) * 100));
    fill.style.width = `${pct.toFixed(1)}%`;
    track.appendChild(fill);

    const lat = document.createElement("div");
    lat.className = "wf-lat";
    lat.textContent = `${Number(step.latency_ms || 0).toFixed(1)} ms`;

    head.append(nameWrap, track, lat);
    row.appendChild(head);

    if (step.description) {
      const desc = document.createElement("div");
      desc.className = "wf-desc";
      desc.textContent = step.description;
      row.appendChild(desc);
    }
    if (step.metadata && Object.keys(step.metadata).length) {
      const meta = document.createElement("div");
      meta.className = "wf-meta";
      const entries = Object.entries(step.metadata).filter(([k, v]) => k !== "handoffs" && v !== null && v !== undefined);
      meta.textContent = entries.map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join("  ·  ");
      if (meta.textContent) row.appendChild(meta);

      //- hiển thị riêng danh sách handoff dạng dòng gọn dễ đọc cho lean supervisor
      const handoffs = Array.isArray(step.metadata.handoffs) ? step.metadata.handoffs : [];
      for (const h of handoffs) {
        const hLine = document.createElement("div");
        hLine.className = "wf-meta";
        const toolsTxt = Array.isArray(h.selected_tools) && h.selected_tools.length ? ` · tools=[${h.selected_tools.join(", ")}]` : "";
        const errTxt = h.error ? ` · error=${h.error}` : "";
        hLine.textContent = `↪ ${h.from_agent || "supervisor"} → ${h.to_agent || "?"} [${h.status || "?"}]${toolsTxt}${errTxt}`;
        row.appendChild(hLine);
      }
    }
    container.appendChild(row);
  }
  return container;
}


export function getRoutingStep(steps) {
  if (!Array.isArray(steps)) return null;
  return steps.find((s) => s && s.name === "intent_routing" && s.metadata) || null;
}

//- tìm step thực thi llm/graph chứa graph_mode, handoffs và pending_approval_id
export function getExecutionStep(steps) {
  if (!Array.isArray(steps)) return null;
  return steps.find((s) => s && (s.name === "llm_invoke" || s.name === "llm_stream") && s.metadata) || null;
}

//- tạo thanh chip tóm tắt intent routing và chế độ graph ngay dưới tin nhắn chat
export function buildRoutingChipRow(step, execStep = null) {
  const m = step.metadata || {};
  const row = document.createElement("div");
  row.className = "routing-chip-row";

  const intentBadge = document.createElement("span");
  const intentVal = m.intent || "UNKNOWN";
  intentBadge.className = `badge intent intent-${intentVal}`;
  intentBadge.textContent = intentVal;

  const confPct = Math.round(Number(m.confidence ?? 0) * 100);
  const info = document.createElement("span");
  info.className = "mono";
  info.textContent = `${m.matched_layer || "-"} · ${confPct}% · role=${m.routing_role || "-"} · ${Number(m.router_latency_ms ?? step.latency_ms ?? 0).toFixed(2)}ms`;

  const sel = Array.isArray(m.selected_tools) ? m.selected_tools : [];
  const deniedCount = m.denied_tools && typeof m.denied_tools === "object" ? Object.keys(m.denied_tools).length : 0;

  const selBadge = document.createElement("span");
  selBadge.className = "badge ok";
  selBadge.textContent = `Selected: ${sel.length}`;
  selBadge.title = sel.length ? sel.join(", ") : "Không chọn tool nào";

  row.append(intentBadge, info, selBadge);
  if (execStep && execStep.metadata && execStep.metadata.graph_mode) {
    const modeBadge = document.createElement("span");
    const gm = execStep.metadata.graph_mode;
    modeBadge.className = `badge ${gm === "virtual_team" ? "ok" : ""}`;
    const hc = Number(execStep.metadata.handoff_count || 0);
    modeBadge.textContent = gm === "virtual_team" ? `virtual_team · handoffs=${hc}` : "direct_agent";
    row.appendChild(modeBadge);
  }
  if (deniedCount > 0) {
    const denBadge = document.createElement("span");
    denBadge.className = "badge err";
    denBadge.textContent = `RBAC chặn: ${deniedCount}`;
    row.appendChild(denBadge);
  }
  if (sel.length) {
    const names = document.createElement("span");
    names.style.cssText = "width:100%;color:#86efac;font-family:var(--mono);font-size:11px;";
    names.textContent = `→ Tools: ${sel.join(", ")}`;
    row.appendChild(names);
  }
  return row;
}

//- dựng panel phân tích chi tiết intent routing và lọc tool trong tab Logs
export function buildRoutingPanel(step) {
  const m = step.metadata || {};
  const panel = document.createElement("div");
  panel.className = "routing-panel";

  const head = document.createElement("div");
  head.className = "routing-panel-head";
  const h4 = document.createElement("h4");
  h4.textContent = "Intent Routing & Tool Filtering";
  const intentBadge = document.createElement("span");
  const intentVal = m.intent || "UNKNOWN";
  intentBadge.className = `badge intent intent-${intentVal}`;
  intentBadge.textContent = intentVal;
  const latBadge = document.createElement("span");
  latBadge.className = "badge mono";
  latBadge.textContent = `${Number(m.router_latency_ms ?? step.latency_ms ?? 0).toFixed(3)} ms`;
  head.append(h4, intentBadge, latBadge);
  panel.appendChild(head);

  const grid = document.createElement("div");
  grid.className = "routing-grid";
  [
    ["Confidence", `${Math.round(Number(m.confidence ?? 0) * 100)}%`],
    ["Matched Layer", m.matched_layer || "—"],
    ["Routing Role", m.routing_role || "—"],
    ["Router Reason", m.router_reason || "—"],
    ["Filter Policy", m.reason || "—"],
  ].forEach(([lbl, val]) => {
    const box = document.createElement("div");
    box.className = "routing-stat";
    box.innerHTML = `<div class="lbl">${lbl}</div><div class="val"></div>`;
    box.querySelector(".val").textContent = String(val);
    grid.appendChild(box);
  });
  panel.appendChild(grid);

  const clauses = Array.isArray(m.active_clauses) ? m.active_clauses : [];
  const entities = Array.isArray(m.detected_entities) ? m.detected_entities : [];
  if (clauses.length || entities.length) {
    const extra = document.createElement("div");
    extra.className = "wf-meta";
    const parts = [];
    if (clauses.length) parts.push(`Active clauses (sau lọc phủ định): ${JSON.stringify(clauses)}`);
    if (entities.length) parts.push(`Entities phát hiện: ${entities.join(", ")}`);
    extra.textContent = parts.join("\n");
    panel.appendChild(extra);
  }

  const selected = Array.isArray(m.selected_tools) ? m.selected_tools : [];
  const allowed = Array.isArray(m.allowed_tools) ? m.allowed_tools : [];
  const filteredOut = allowed.filter((n) => !selected.includes(n));
  const deniedEntries = m.denied_tools && typeof m.denied_tools === "object" ? Object.entries(m.denied_tools) : [];

  const renderChipGroup = (title, items, cls) => {
    const grp = document.createElement("div");
    grp.className = "tool-chip-group";
    const lbl = document.createElement("div");
    lbl.style.cssText = "font-size:11px;color:var(--muted);";
    lbl.textContent = `${title} (${items.length})`;
    const list = document.createElement("div");
    list.className = "tool-chip-list";
    if (!items.length) {
      const empty = document.createElement("span");
      empty.style.cssText = "font-size:11.5px;color:var(--muted);font-style:italic;";
      empty.textContent = "— không có —";
      list.appendChild(empty);
    } else {
      for (const item of items) {
        const chip = document.createElement("span");
        chip.className = `tool-chip ${cls}`;
        chip.textContent = item;
        list.appendChild(chip);
      }
    }
    grp.append(lbl, list);
    panel.appendChild(grp);
  };

  renderChipGroup("Selected Tools (gửi cho LLM)", selected, "selected");
  renderChipGroup("Allowed nhưng bị lọc bớt theo Intent", filteredOut, "filtered");
  renderChipGroup(
    "Denied by RBAC tầng Tool",
    deniedEntries.map(([name, reason]) => `${name} (${reason})`),
    "denied"
  );

  const scores = Array.isArray(m.tool_scores) ? m.tool_scores : [];
  if (scores.length) {
    const table = document.createElement("table");
    table.className = "score-table";
    table.innerHTML = "<thead><tr><th>Top BM25 Tool</th><th>Score</th><th>Matched Terms</th></tr></thead><tbody></tbody>";
    const tbody = table.querySelector("tbody");
    for (const s of scores) {
      const tr = document.createElement("tr");
      const tdName = document.createElement("td");
      tdName.textContent = s.tool_name || s.tool_id || "-";
      const tdScore = document.createElement("td");
      tdScore.textContent = Number(s.score ?? 0).toFixed(4);
      const tdTerms = document.createElement("td");
      tdTerms.textContent = Array.isArray(s.matched_terms) ? s.matched_terms.join(", ") : "-";
      tr.append(tdName, tdScore, tdTerms);
      tbody.appendChild(tr);
    }
    panel.appendChild(table);
  }

  return panel;
}

