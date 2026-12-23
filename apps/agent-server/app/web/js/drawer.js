//- điều khiển drawer trượt phải hiển thị chi tiết agent và toàn bộ tools
import { $, state, getApiKey, setStatus } from "./state.js";
import { loadAgents, onAgentChanged, getEffectiveToolsForAgent } from "./agents.js";
import { switchTab } from "./logs.js";

export function toggleAgentDetail(forceOpen) {
  const box = $("agentDetailBox");
  const backdrop = $("agentDrawerBackdrop");
  const opening = typeof forceOpen === "boolean" ? forceOpen : !box.classList.contains("open");
  if (opening && $("panelLogs").classList.contains("active")) {
    switchTab("chat");
  }
  box.classList.toggle("open", opening);
  backdrop.classList.toggle("open", opening);
  if (opening) renderAgentDetail();
}

export function switchDrawerTab(tab) {
  state.drawerTab = tab;
  ["overview", "tools", "json"].forEach((t) => {
    const cap = t.charAt(0).toUpperCase() + t.slice(1);
    $(`drwTab${cap}`).classList.toggle("active", t === tab);
  });
  renderDrawerContent();
}

export function copyAgentId() {
  const id = state.currentDrawerAgent?.id || $("agentSelect").value || "";
  if (!id) return;
  navigator.clipboard?.writeText(id);
  setStatus(`Đã copy Agent ID: ${id}`);
}

//- hợp nhất 6 tool built-in mặc định và tool của agent trong redis (trùng tên ưu tiên bản redis)

export async function renderAgentDetail(skipAutoLoad = false) {
  const apiKey = getApiKey();
  const project = $("projectCode").value.trim();
  const tenant = $("tenantId").value.trim() || "default";

  if (!skipAutoLoad && !state.loadedAgents.length && apiKey && project) {
    await loadAgents();
    return;
  }

  const selectedId = $("agentSelect").value;
  if (!selectedId) {
    state.currentDrawerAgent = null;
    $("agentDrawerBadge").textContent = "AUTO";
    $("agentDrawerBadge").className = "badge accent";
    $("agentDetailTitle").textContent = `Tổng quan (${state.loadedAgents.length} agent)`;
    $("agentDrawerSub").textContent = `${project || "—"} / ${tenant}`;
    $("drwTabTools").textContent = `Tools (${state.loadedTools.length + state.builtinTools.length})`;
    renderDrawerContent();
    return;
  }

  let agent = state.loadedAgents.find((a) => a.id === selectedId) || null;
  if (apiKey && project) {
    try {
      const res = await fetch(
        `/api/agent/agents/${encodeURIComponent(selectedId)}?project_code=${encodeURIComponent(project)}&tenant_id=${encodeURIComponent(tenant)}`,
        { headers: { Authorization: `Bearer ${apiKey}` } }
      );
      if (res.ok) agent = await res.json();
    } catch (_err) {
      //- fallback dùng bản agent đã nạp sẵn từ ecosystem
    }
  }
  state.currentDrawerAgent = agent;
  if (!agent) {
    $("agentDrawerBadge").textContent = "ERR";
    $("agentDrawerBadge").className = "badge err";
    $("agentDetailTitle").textContent = `Không tải được: ${selectedId}`;
    $("agentDrawerSub").textContent = `${project || "—"} / ${tenant}`;
    renderDrawerContent();
    return;
  }

  const effTools = getEffectiveToolsForAgent(agent);
  $("agentDrawerBadge").textContent = agent.access_level || "PUBLIC";
  $("agentDrawerBadge").className = `badge ${agent.access_level || "PUBLIC"}`;
  $("agentDetailTitle").textContent = agent.name || agent.id;
  $("agentDrawerSub").textContent = `${agent.id} · ${project} / ${agent.tenant_id || tenant}`;
  $("drwTabTools").textContent = `Tools (${effTools.length})`;
  renderDrawerContent();
}

export function renderDrawerContent() {
  const body = $("agentDrawerBody");
  body.innerHTML = "";
  const agent = state.currentDrawerAgent;

  if (!agent) {
    const empty = document.createElement("div");
    empty.className = "drawer-section";
    if (state.drawerTab === "tools") {
      const allTools = [
        ...state.loadedTools.map((t) => ({ ...t, _origin: "agent_redis" })),
        ...state.builtinTools.map((t) => ({ ...t, _origin: "builtin_default" })),
      ];
      renderToolsListInto(body, allTools);
      return;
    }
    if (state.drawerTab === "json") {
      const pre = document.createElement("pre");
      pre.textContent = JSON.stringify({ agents: state.loadedAgents, tools: state.loadedTools, builtins: state.builtinTools }, null, 2);
      body.appendChild(pre);
      return;
    }
    const hint = document.createElement("div");
    hint.style.cssText = "color:var(--text-2);font-size:12.5px;";
    hint.textContent = !state.loadedAgents.length
      ? "Nhập API_KEY và project_code rồi bấm Tải lại để nạp danh sách agent & tools."
      : "Đang ở chế độ Tự chọn theo RBAC. Chọn 1 agent cụ thể bên sidebar hoặc nhấn trực tiếp vào thẻ bên dưới:";
    empty.appendChild(hint);
    state.loadedAgents.forEach((ag) => {
      const row = document.createElement("button");
      row.className = "btn";
      row.style.cssText = "justify-content:flex-start;text-align:left;width:100%;";
      row.innerHTML = `<span class="badge ${ag.access_level || "PUBLIC"}">${ag.access_level || "PUBLIC"}</span><span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;"></span><span class="mono" style="color:var(--muted);font-size:11px;"></span>`;
      row.children[1].textContent = ag.name || ag.id;
      row.children[2].textContent = ag.id;
      row.onclick = () => {
        $("agentSelect").value = ag.id;
        onAgentChanged();
        renderAgentDetail(true);
      };
      empty.appendChild(row);
    });
    body.appendChild(empty);
    return;
  }

  const effTools = getEffectiveToolsForAgent(agent);

  if (state.drawerTab === "overview") {
    //- thẻ mô tả agent
    const infoSec = document.createElement("div");
    infoSec.className = "drawer-section";
    infoSec.innerHTML = '<div class="drawer-section-title">Thông tin cơ bản</div>';
    if (agent.description) {
      const desc = document.createElement("div");
      desc.style.cssText = "font-size:12.5px;color:var(--text-2);line-height:1.55;";
      desc.textContent = agent.description;
      infoSec.appendChild(desc);
    }
    const grid = document.createElement("div");
    grid.className = "meta-grid";
    [
      ["Agent ID", agent.id, true],
      ["Tenant", agent.tenant_id || "default", true],
      ["Access Level", agent.access_level || "PUBLIC", false],
      ["Model Override", agent.model || "Dùng LLM Gateway mặc định", true],
      ["Trạng thái", agent.is_active === false ? "Inactive" : "Active", false],
      ["Tổng Tools hiệu lực", `${effTools.length} (${state.builtinTools.length} built-in)`, false],
    ].forEach(([k, v, mono]) => {
      const it = document.createElement("div");
      it.className = "meta-item";
      it.innerHTML = `<div class="k">${k}</div><div class="v${mono ? " mono" : ""}"></div>`;
      it.querySelector(".v").textContent = String(v);
      grid.appendChild(it);
    });
    infoSec.appendChild(grid);
    body.appendChild(infoSec);

    //- phân quyền & rag datasets
    const accessSec = document.createElement("div");
    accessSec.className = "drawer-section";
    accessSec.innerHTML = '<div class="drawer-section-title">Phân quyền &amp; Tri thức RAG</div>';
    const rolesRow = document.createElement("div");
    rolesRow.className = "tag-row";
    const roles = Array.isArray(agent.allowed_roles) ? agent.allowed_roles : [];
    if (roles.length) {
      roles.forEach((r) => {
        const b = document.createElement("span");
        b.className = "badge accent";
        b.textContent = r;
        rolesRow.appendChild(b);
      });
    } else {
      const b = document.createElement("span");
      b.style.cssText = "font-size:12px;color:var(--muted);";
      b.textContent = "allowed_roles: áp theo access_level / role_policy";
      rolesRow.appendChild(b);
    }
    accessSec.appendChild(rolesRow);

    const dsRow = document.createElement("div");
    dsRow.className = "tag-row";
    const datasets = Array.isArray(agent.rag_dataset_ids) ? agent.rag_dataset_ids : [];
    if (datasets.length) {
      datasets.forEach((d) => {
        const b = document.createElement("span");
        b.className = "badge mono";
        b.textContent = `RAG: ${d}`;
        dsRow.appendChild(b);
      });
      accessSec.appendChild(dsRow);
    }
    body.appendChild(accessSec);

    //- system prompt
    const promptSec = document.createElement("div");
    promptSec.className = "drawer-section";
    const pHead = document.createElement("div");
    pHead.className = "drawer-section-title";
    pHead.innerHTML = "<span>System Prompt</span>";
    const cpBtn = document.createElement("button");
    cpBtn.className = "btn btn-ghost btn-sm";
    cpBtn.textContent = "Copy";
    cpBtn.onclick = () => {
      navigator.clipboard?.writeText(agent.system_prompt || "");
      cpBtn.textContent = "Đã copy";
      setTimeout(() => (cpBtn.textContent = "Copy"), 1200);
    };
    pHead.appendChild(cpBtn);
    promptSec.appendChild(pHead);
    const pPre = document.createElement("pre");
    pPre.style.maxHeight = "220px";
    pPre.textContent = agent.system_prompt || "(chưa cấu hình system_prompt)";
    promptSec.appendChild(pPre);
    body.appendChild(promptSec);

    //- nút chuyển nhanh sang tab tools
    const quickBtn = document.createElement("button");
    quickBtn.className = "btn btn-primary";
    quickBtn.textContent = `Xem đủ ${effTools.length} tools của agent →`;
    quickBtn.onclick = () => switchDrawerTab("tools");
    body.appendChild(quickBtn);

    if (agent.metadata && Object.keys(agent.metadata).length) {
      const metaSec = document.createElement("div");
      metaSec.className = "drawer-section";
      metaSec.innerHTML = '<div class="drawer-section-title">Metadata</div>';
      const mPre = document.createElement("pre");
      mPre.textContent = JSON.stringify(agent.metadata, null, 2);
      metaSec.appendChild(mPre);
      body.appendChild(metaSec);
    }
  } else if (state.drawerTab === "tools") {
    renderToolsListInto(body, effTools);
  } else {
    const jHead = document.createElement("div");
    jHead.style.cssText = "display:flex;justify-content:flex-end;";
    const copyJsonBtn = document.createElement("button");
    copyJsonBtn.className = "btn btn-sm";
    copyJsonBtn.textContent = "Copy Raw JSON";
    const payload = { agent, effective_tools: effTools };
    copyJsonBtn.onclick = () => {
      navigator.clipboard?.writeText(JSON.stringify(payload, null, 2));
      copyJsonBtn.textContent = "Đã copy";
      setTimeout(() => (copyJsonBtn.textContent = "Copy Raw JSON"), 1200);
    };
    jHead.appendChild(copyJsonBtn);
    const pre = document.createElement("pre");
    pre.textContent = JSON.stringify(payload, null, 2);
    body.append(jHead, pre);
  }
}

export function renderToolsListInto(container, tools) {
  const toolbar = document.createElement("div");
  toolbar.className = "tool-toolbar";
  const search = document.createElement("input");
  search.placeholder = "Tìm theo tên, mô tả, endpoint...";
  search.value = state.drawerToolQuery;
  search.oninput = (ev) => {
    state.drawerToolQuery = ev.target.value;
    renderToolGroups();
  };
  const pills = document.createElement("div");
  pills.className = "filter-pills";
  pills.style.flexWrap = "wrap";
  [
    ["all", "Tất cả"],
    ["builtin", "Built-in"],
    ["custom", "HTTP / MCP"],
    ["read", "Read"],
    ["write", "Write"],
    ["destructive", "Destructive"],
  ].forEach(([key, label]) => {
    const p = document.createElement("button");
    p.className = `pill${state.drawerToolFilter === key ? " active" : ""}`;
    p.textContent = label;
    p.onclick = () => {
      state.drawerToolFilter = key;
      pills.querySelectorAll(".pill").forEach((el) => el.classList.remove("active"));
      p.classList.add("active");
      renderToolGroups();
    };
    pills.appendChild(p);
  });
  toolbar.append(search, pills);
  container.appendChild(toolbar);

  const groupsWrap = document.createElement("div");
  groupsWrap.style.cssText = "display:flex;flex-direction:column;gap:8px;";
  container.appendChild(groupsWrap);

  function buildToolCard(tool) {
    const card = document.createElement("div");
    card.className = "tool-card";
    const head = document.createElement("button");
    head.type = "button";
    head.className = "tool-card-head";

    const main = document.createElement("div");
    main.className = "tool-card-main";
    const top = document.createElement("div");
    top.className = "tool-card-top";
    const nm = document.createElement("span");
    nm.className = "tool-card-name";
    nm.textContent = tool.name || tool.id;
    top.appendChild(nm);

    const lvl = tool.access_level || "read";
    const lvlBadge = document.createElement("span");
    lvlBadge.className = `badge ${lvl === "destructive" ? "err" : (lvl === "write" ? "warn" : "ok")}`;
    lvlBadge.textContent = lvl;
    top.appendChild(lvlBadge);

    const srcBadge = document.createElement("span");
    srcBadge.className = `badge ${tool.source === "builtin" ? "accent" : ""}`;
    srcBadge.textContent = tool._origin === "builtin_default" ? "built-in (mặc định)" : (tool.source || "http");
    top.appendChild(srcBadge);

    if (tool.requires_hitl) {
      const hitlBadge = document.createElement("span");
      hitlBadge.className = "badge err";
      hitlBadge.textContent = "HITL";
      top.appendChild(hitlBadge);
    }

    const desc = document.createElement("div");
    desc.className = "tool-card-desc";
    desc.textContent = tool.description || "(không có mô tả)";
    main.append(top, desc);

    const chev = document.createElement("span");
    chev.className = "tool-card-chev";
    chev.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M9 18l6-6-6-6"/></svg>';

    head.append(main, chev);
    head.onclick = () => card.classList.toggle("expanded");

    const detail = document.createElement("div");
    detail.className = "tool-card-detail";
    const lines = [];
    if (tool.endpoint) lines.push(`${(tool.method || "POST").toUpperCase()} ${tool.endpoint}`);
    lines.push(`mode=${tool.execution_mode || "proxy"} · timeout=${tool.timeout_seconds ?? 30}s · tenant=${tool.tenant_id || "default"}`);
    if (Array.isArray(tool.allowed_roles) && tool.allowed_roles.length) {
      lines.push(`allowed_roles: ${tool.allowed_roles.join(", ")}`);
    }
    const metaTxt = document.createElement("div");
    metaTxt.className = "wf-meta";
    metaTxt.textContent = lines.join("\n");
    detail.appendChild(metaTxt);

    if (tool.input_schema && Object.keys(tool.input_schema).length) {
      const lbl = document.createElement("div");
      lbl.style.cssText = "font-size:10.5px;color:var(--muted);text-transform:uppercase;letter-spacing:0.05em;";
      lbl.textContent = "input_schema";
      const pre = document.createElement("pre");
      pre.textContent = JSON.stringify(tool.input_schema, null, 2);
      detail.append(lbl, pre);
    }
    if (tool.metadata && tool.metadata.mock_response) {
      const lbl = document.createElement("div");
      lbl.style.cssText = "font-size:10.5px;color:var(--muted);text-transform:uppercase;letter-spacing:0.05em;";
      lbl.textContent = "mock_response";
      const pre = document.createElement("pre");
      pre.textContent = JSON.stringify(tool.metadata.mock_response, null, 2);
      detail.append(lbl, pre);
    }

    card.append(head, detail);
    return card;
  }

  function renderToolGroups() {
    groupsWrap.innerHTML = "";
    const q = state.drawerToolQuery.trim().toLowerCase();
    const filtered = tools.filter((t) => {
      if (state.drawerToolFilter === "builtin" && t.source !== "builtin") return false;
      if (state.drawerToolFilter === "custom" && t.source === "builtin") return false;
      if (["read", "write", "destructive"].includes(state.drawerToolFilter) && t.access_level !== state.drawerToolFilter) return false;
      if (q) {
        const hay = `${t.name || ""} ${t.id || ""} ${t.description || ""} ${t.endpoint || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    if (!filtered.length) {
      const empty = document.createElement("div");
      empty.style.cssText = "color:var(--muted);font-size:12px;padding:10px 2px;";
      empty.textContent = "Không có tool nào khớp bộ lọc.";
      groupsWrap.appendChild(empty);
      return;
    }
    const customTools = filtered.filter((t) => t.source !== "builtin");
    const sysBuiltins = filtered.filter((t) => t.source === "builtin");
    if (customTools.length) {
      const lbl = document.createElement("div");
      lbl.className = "tool-group-label";
      lbl.textContent = `Tools nghiệp vụ của Agent (${customTools.length})`;
      groupsWrap.appendChild(lbl);
      customTools.forEach((t) => groupsWrap.appendChild(buildToolCard(t)));
    }
    if (sysBuiltins.length) {
      const lbl = document.createElement("div");
      lbl.className = "tool-group-label";
      lbl.textContent = `Built-in mặc định hệ thống (${sysBuiltins.length})`;
      groupsWrap.appendChild(lbl);
      sysBuiltins.forEach((t) => groupsWrap.appendChild(buildToolCard(t)));
    }
  }

  renderToolGroups();
}

