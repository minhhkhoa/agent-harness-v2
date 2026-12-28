//- nạp danh sách agent, tool từ redis kèm 6 built-in mặc định của hệ thống
import { $, state, getApiKey, setStatus } from "./state.js";
import { renderAgentDetail } from "./drawer.js";
import { renderDemoToolsPanel } from "./demo_tools.js";

export function updateAgentBanner() {
  const selectedId = $("agentSelect").value;
  const project = $("projectCode").value.trim() || "—";
  const tenant = $("tenantId").value.trim() || "default";
  const agent = state.loadedAgents.find((a) => a.id === selectedId);
  const badge = $("bannerLevel");
  if (agent) {
    badge.textContent = agent.access_level || "PUBLIC";
    badge.className = `badge ${agent.access_level || "PUBLIC"}`;
    $("bannerAgentName").textContent = agent.name || agent.id;
    $("bannerAgentSub").textContent = `${agent.id} · ${project} / ${tenant}`;
  } else {
    badge.textContent = "AUTO";
    badge.className = "badge accent";
    $("bannerAgentName").textContent = "Tự chọn theo RBAC";
    $("bannerAgentSub").textContent = `${project} / ${tenant} · ${state.loadedAgents.length} agent`;
  }
}

export async function loadAgents() {
  const apiKey = getApiKey();
  const project = $("projectCode").value.trim();
  const tenant = $("tenantId").value.trim() || "default";
  const select = $("agentSelect");
  const prev = select.value;

  if (!apiKey || !project) {
    state.loadedAgents = [];
    select.innerHTML = '<option value="">— nhập API_KEY để nạp —</option>';
    updateAgentBanner();
    return;
  }

  try {
    const [ecoRes, builtinRes] = await Promise.all([
      fetch(
        `/api/agent/ecosystem?project_code=${encodeURIComponent(project)}&tenant_id=${encodeURIComponent(tenant)}`,
        { headers: { Authorization: `Bearer ${apiKey}` } }
      ),
      fetch("/api/agent/builtins", { headers: { Authorization: `Bearer ${apiKey}` } }).catch(() => null),
    ]);
    if (!ecoRes.ok) {
      state.loadedAgents = [];
      state.loadedTools = [];
      select.innerHTML = '<option value="">— lỗi nạp agent —</option>';
      updateAgentBanner();
      setStatus(`Lỗi nạp agent (${ecoRes.status})`);
      return;
    }
    const eco = await ecoRes.json();
    state.loadedAgents = Array.isArray(eco.agents) ? eco.agents : [];
    state.loadedTools = Array.isArray(eco.tools) ? eco.tools : [];
    if (builtinRes && builtinRes.ok) {
      state.builtinTools = await builtinRes.json();
    }
    select.innerHTML = '<option value="">— tự chọn theo RBAC —</option>';
    for (const ag of state.loadedAgents) {
      const opt = document.createElement("option");
      opt.value = ag.id;
      opt.textContent = `${ag.name || ag.id} (${ag.id})`;
      select.appendChild(opt);
    }
    if (prev && state.loadedAgents.some((a) => a.id === prev)) select.value = prev;
    else if (state.loadedAgents.length === 1) select.value = state.loadedAgents[0].id;
    updateAgentBanner();
    renderDemoToolsPanel();
    setStatus(`Đã nạp ${state.loadedAgents.length} agent (${project}/${tenant})`);
    if ($("agentDetailBox").classList.contains("open")) renderAgentDetail(true);
  } catch (err) {
    setStatus(`Lỗi nạp agent: ${err}`);
  }
}

export function scheduleLoadAgents() {
  clearTimeout(state.reloadAgentsTimer);
  state.reloadAgentsTimer = setTimeout(loadAgents, 350);
}

export function onAgentChanged() {
  updateAgentBanner();
  renderDemoToolsPanel();
  if ($("agentDetailBox").classList.contains("open")) renderAgentDetail();
}


export function getEffectiveToolsForAgent(agent) {
  const byName = new Map();
  for (const bt of state.builtinTools) {
    byName.set(bt.name, { ...bt, _origin: "builtin_default" });
  }
  const redisById = new Map(state.loadedTools.map((t) => [t.id, t]));
  const ids = agent && Array.isArray(agent.tool_ids) ? agent.tool_ids : [];
  for (const tid of ids) {
    const tool = redisById.get(tid);
    if (tool) {
      byName.set(tool.name, { ...tool, _origin: "agent_redis" });
    }
  }
  return Array.from(byName.values());
}

