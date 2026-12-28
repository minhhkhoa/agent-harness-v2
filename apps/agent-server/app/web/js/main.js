//- điểm khởi tạo ứng dụng playground, gắn event listener và khôi phục cấu hình cục bộ
import { $, newSession, toggleSidebar } from "./state.js";
import { loadAgents, scheduleLoadAgents, onAgentChanged, updateAgentBanner } from "./agents.js";
import { toggleAgentDetail, switchDrawerTab, copyAgentId } from "./drawer.js";
import {
  loadSavedDisabledTools,
  renderDemoToolsPanel,
  toggleDemoTool,
  disableAllDemoTools,
  enableAllDemoTools,
  openToolSchemaModal,
  closeToolSchemaModal,
  copyToolSchemaJson,
} from "./demo_tools.js";
import { useQuickPrompt, clearChatUI, sendSync, sendStream, stopStream } from "./chat.js";
import {
  switchTab,
  switchLogsView,
  refreshCurrentLogsView,
  setTraceFilter,
  renderTraceList,
  renderConsoleLogs,
  toggleLogStream,
  clearConsoleLogs,
  toggleConsoleAutoScroll,
  scrollConsoleBottom,
  applySessionFilter,
  clearSessionFilter,
  copySelectedTrace,
  clearAllLogs,
  setTraceViewMode,
  toggleAllTraceSteps,
  toggleInvToolDesc,
  renderAgentsInventoryTab,
  loadUsage,
} from "./logs.js";

//- gán các hàm xử lý sự kiện lên window để dùng trực tiếp trong markup html
Object.assign(window, {
  toggleSidebar,
  newSession,
  loadAgents,
  onAgentChanged,
  toggleAgentDetail,
  switchDrawerTab,
  copyAgentId,
  toggleDemoTool,
  disableAllDemoTools,
  enableAllDemoTools,
  openToolSchemaModal,
  closeToolSchemaModal,
  copyToolSchemaJson,
  useQuickPrompt,
  clearChatUI,
  sendSync,
  sendStream,
  stopStream,
  switchTab,
  switchLogsView,
  refreshCurrentLogsView,
  setTraceFilter,
  renderTraceList,
  renderConsoleLogs,
  toggleLogStream,
  clearConsoleLogs,
  toggleConsoleAutoScroll,
  scrollConsoleBottom,
  applySessionFilter,
  clearSessionFilter,
  copySelectedTrace,
  clearAllLogs,
  setTraceViewMode,
  toggleAllTraceSteps,
  toggleInvToolDesc,
  renderAgentsInventoryTab,
  loadUsage,
});

document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") {
    if ($("toolSchemaModal")?.classList.contains("open")) {
      closeToolSchemaModal();
      return;
    }
    if ($("agentDetailBox").classList.contains("open")) {
      toggleAgentDetail(false);
    }
  }
});

$("input").addEventListener("keydown", (ev) => {
  //- bỏ qua khi đang gõ bộ gõ tiếng việt (ime composing)
  if (ev.isComposing) return;
  if (ev.key === "Enter" && !ev.shiftKey) {
    ev.preventDefault();
    sendStream();
  }
});

["apiKey", "projectCode", "tenantId"].forEach((id) => {
  $(id).addEventListener("input", scheduleLoadAgents);
});

//- tự tạo session mới và làm sạch khung chat khi đổi role_code trên playground để tránh nhiễm ngữ cảnh hoặc nhìn nhầm phiên
$("roleCode").addEventListener("change", () => {
  newSession();
  clearChatUI();
});

const savedApiKey = localStorage.getItem("ahv2_api_key");
const savedLogsKey = localStorage.getItem("ahv2_logs_key");
const savedProject = localStorage.getItem("ahv2_project");
const savedTenant = localStorage.getItem("ahv2_tenant");
const savedSession = localStorage.getItem("ahv2_session");
if (savedApiKey) $("apiKey").value = savedApiKey;
if (savedLogsKey) $("logsKey").value = savedLogsKey;
if (savedProject) $("projectCode").value = savedProject;
if (savedTenant) $("tenantId").value = savedTenant;
if (savedSession) $("sessionId").value = savedSession;
else newSession();
loadSavedDisabledTools();
updateAgentBanner();
renderDemoToolsPanel();
if (savedApiKey) loadAgents();

if (window.location.pathname === "/logs" || window.location.hash === "#logs") {
  switchTab("logs");
}
