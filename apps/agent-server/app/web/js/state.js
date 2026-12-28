//- quản lý state dùng chung, localStorage, session và trạng thái giao diện
export const $ = (id) => document.getElementById(id);

export const state = {
  logEventSource: null,
  loadedAgents: [],
  loadedTools: [],
  builtinTools: [],
  disabledTools: new Set(),
  allTraces: [],
  traceFilter: "all",
  traceSessionFilter: "",
  traceViewMode: "tree",
  consoleAutoScroll: true,
  selectedTraceId: null,
  detailTab: "timeline",
  consoleEntries: [],
  drawerTab: "overview",
  drawerToolFilter: "all",
  drawerToolQuery: "",
  currentDrawerAgent: null,
  reloadAgentsTimer: null,
  activeStreamController: null,
  isSendingRequest: false,
};

export function setStatus(text) {
  $("statusBanner").textContent = text;
}

export function toggleSidebar() {
  $("sidebar").classList.toggle("collapsed");
}

export function persistConfig(onUpdateBanner) {
  const apiKey = $("apiKey").value.trim();
  const logsKey = $("logsKey").value.trim();
  if (apiKey) localStorage.setItem("ahv2_api_key", apiKey);
  if (logsKey) localStorage.setItem("ahv2_logs_key", logsKey);
  localStorage.setItem("ahv2_project", $("projectCode").value.trim());
  localStorage.setItem("ahv2_tenant", $("tenantId").value.trim());
  localStorage.setItem("ahv2_session", $("sessionId").value.trim());
  if (typeof onUpdateBanner === "function") onUpdateBanner();
}

export function getApiKey() {
  persistConfig();
  return $("apiKey").value.trim() || localStorage.getItem("ahv2_api_key") || "";
}

export function getLogsKey() {
  persistConfig();
  return $("logsKey").value.trim() || localStorage.getItem("ahv2_logs_key") || "";
}

export function newSession() {
  const id = `sess_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
  $("sessionId").value = id;
  persistConfig();
  setStatus(`Session mới: ${id}`);
}

export function markNewLog(isError) {
  if (!$("panelLogs").classList.contains("active")) {
    $("logsDot").classList.add("show");
    $("logsDot").classList.toggle("err", !!isError);
  }
}
