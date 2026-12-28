//- xử lý chat sync, sse stream kèm trạng thái chờ phản hồi và nút dừng
import { $, state, getApiKey, setStatus, markNewLog } from "./state.js";
import { getRoutingStep, getExecutionStep, buildRoutingChipRow, buildWaterfallElement } from "./routing.js";
import { switchTab } from "./logs.js";
import { getActiveDisabledToolsList } from "./demo_tools.js";

export function useQuickPrompt(text) {
  $("input").value = text;
  $("input").focus();
}


/* CHAT */
export function clearChatUI() {
  $("messages").innerHTML = '<div class="empty-state"><h4>Đã xóa màn hình UI</h4><p>Checkpoint Redis vẫn giữ nguyên theo session_id để anh tiếp tục test memory.</p></div>';
}

//- render markdown an toàn bằng marked + dompurify, fallback về text thuần nếu chưa tải thư viện
function renderMarkdown(bubble, text) {
  const raw = String(text ?? "");
  bubble.dataset.rawText = raw;
  if (window.marked && window.DOMPurify) {
    const html = window.marked.parse(raw, { breaks: true, gfm: true });
    const clean = window.DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
    bubble.innerHTML = clean;
    bubble.classList.add("markdown");
    for (const a of bubble.querySelectorAll("a[href]")) {
      a.setAttribute("target", "_blank");
      a.setAttribute("rel", "noopener noreferrer");
    }
    return;
  }
  bubble.classList.remove("markdown");
  bubble.textContent = raw;
}

export function createMsgBubble(role, text) {
  const box = $("messages");
  const empty = box.querySelector(".empty-state");
  if (empty) empty.remove();
  const wrap = document.createElement("div");
  wrap.className = `msg ${role}`;
  const bubble = document.createElement("div");
  bubble.className = "msg-bubble";
  if (role === "assistant" && text) {
    renderMarkdown(bubble, text);
  } else {
    bubble.textContent = text;
  }
  const metaEl = document.createElement("div");
  metaEl.className = "msg-meta";
  const routingEl = document.createElement("div");
  const stepsEl = document.createElement("div");
  stepsEl.className = "inline-steps";
  wrap.append(bubble, routingEl, metaEl, stepsEl);
  box.appendChild(wrap);
  box.scrollTop = box.scrollHeight;
  return { wrap, bubble, routingEl, metaEl, stepsEl };
}

//- tìm step intent_routing trong danh sách steps của lượt chạy

export function attachMeta(msgRef, info) {
  msgRef.metaEl.classList.add("show");
  msgRef.metaEl.innerHTML = "";
  msgRef.routingEl.innerHTML = "";
  const routingStep = getRoutingStep(info.steps);
  const execStep = getExecutionStep(info.steps);
  if (routingStep) {
    msgRef.routingEl.appendChild(buildRoutingChipRow(routingStep, execStep));
  }
  const u = info.usage || {};
  const txt = document.createElement("span");
  const callsTxt = Number(u.llm_calls || 0) > 1 ? ` · ${u.llm_calls} calls` : "";
  txt.innerHTML = `<span class="mono">${(info.trace_id || "").slice(0, 8)}</span> · ${info.agent_id || "-"} · ${info.model || "-"} · <strong>${u.total_tokens ?? 0}</strong> tok${callsTxt} (cache ${u.cached_tokens ?? 0})`;
  msgRef.metaEl.appendChild(txt);

  //- hiển thị nút phê duyệt / từ chối nổi bật ngay trong bubble khi lượt chạy tạm dừng chờ hitl
  const pendingId = execStep && execStep.metadata ? execStep.metadata.pending_approval_id : null;
  if (pendingId) {
    const hitlWrap = document.createElement("div");
    hitlWrap.style.cssText = "display:flex;gap:8px;margin-top:10px;padding-top:10px;border-top:1px solid rgba(255,255,255,0.08);align-items:center;";
    const approveBtn = document.createElement("button");
    approveBtn.className = "btn btn-primary btn-sm";
    approveBtn.textContent = "Phê duyệt";
    const rejectBtn = document.createElement("button");
    rejectBtn.className = "btn btn-danger btn-sm";
    rejectBtn.textContent = "Từ chối";
    const statusNote = document.createElement("span");
    statusNote.style.cssText = "font-size:12px;color:var(--muted);";
    const sendDecision = async (decision) => {
      approveBtn.disabled = true;
      rejectBtn.disabled = true;
      statusNote.textContent = "Đang xử lý...";
      try {
        const res = await fetch("/api/agent/resume", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${getApiKey()}`,
          },
          body: JSON.stringify({
            approval_id: pendingId,
            project_code: $("projectCode").value.trim(),
            tenant_id: $("tenantId").value.trim() || "default",
            session_id: $("sessionId").value.trim() || "sess_default",
            decision,
            decided_by: "playground_user",
          }),
        });
        const data = await res.json();
        if (res.ok) {
          statusNote.textContent = decision === "approve" ? "Đã phê duyệt" : "Đã từ chối";
        } else {
          statusNote.textContent = `Lỗi (${res.status})`;
          approveBtn.disabled = false;
          rejectBtn.disabled = false;
        }
        createMsgBubble("assistant", res.ok ? (data.reply || `HITL: ${data.status}`) : `Lỗi HITL (${res.status}): ${data.message || JSON.stringify(data)}`);
      } catch (err) {
        statusNote.textContent = "Lỗi kết nối";
        approveBtn.disabled = false;
        rejectBtn.disabled = false;
        createMsgBubble("assistant", `Lỗi gọi /api/agent/resume: ${err}`);
      }
    };
    approveBtn.onclick = () => sendDecision("approve");
    rejectBtn.onclick = () => sendDecision("reject");
    hitlWrap.append(approveBtn, rejectBtn, statusNote);
    msgRef.bubble.appendChild(hitlWrap);
  }

  if (Array.isArray(info.steps) && info.steps.length) {
    const totalMs = info.steps.reduce((a, s) => a + Number(s.latency_ms || 0), 0);
    msgRef.stepsEl.innerHTML = "";
    msgRef.stepsEl.appendChild(buildWaterfallElement(info.steps, totalMs));
    const btn = document.createElement("button");
    btn.className = "btn btn-ghost btn-sm";
    btn.textContent = `Steps (${info.steps.length})`;
    btn.onclick = () => {
      const open = msgRef.stepsEl.classList.toggle("open");
      btn.textContent = open ? "Ẩn steps" : `Steps (${info.steps.length})`;
    };
    msgRef.metaEl.appendChild(btn);
  }

  if (info.trace_id) {
    const jumpBtn = document.createElement("button");
    jumpBtn.className = "btn btn-ghost btn-sm";
    jumpBtn.textContent = "Mở trace →";
    jumpBtn.onclick = () => switchTab("logs", info.trace_id);
    msgRef.metaEl.appendChild(jumpBtn);
  }

  const copyBtn = document.createElement("button");
  copyBtn.className = "btn btn-ghost btn-sm";
  copyBtn.textContent = "Copy";
  copyBtn.onclick = () => {
    navigator.clipboard?.writeText(msgRef.bubble.dataset.rawText || msgRef.bubble.textContent || "");
    copyBtn.textContent = "Đã copy";
    setTimeout(() => (copyBtn.textContent = "Copy"), 1200);
  };
  msgRef.metaEl.appendChild(copyBtn);
}

export function buildChatPayload() {
  const apiKey = getApiKey();
  const sessionId = $("sessionId").value.trim() || "sess_default";
  $("sessionId").value = sessionId;
  const disabledTools = getActiveDisabledToolsList();
  return {
    apiKey,
    body: {
      project_code: $("projectCode").value.trim(),
      tenant_id: $("tenantId").value.trim() || "default",
      session_id: sessionId,
      role_code: $("roleCode").value.trim() || null,
      agent_id: $("agentSelect").value || null,
      channel: $("channel").value,
      message: $("input").value.trim(),
      metadata: disabledTools.length ? { disabled_tools: disabledTools } : {},
    },
  };
}

export function setSending(busy, streaming = false) {
  state.isSendingRequest = busy;
  $("btnSync").disabled = busy;
  $("btnStream").disabled = busy;
  $("btnStop").style.display = streaming ? "inline-flex" : "none";
}


export function stopStream() {
  if (state.activeStreamController) {
    state.activeStreamController.abort();
  }
}


export async function sendSync() {
  const { apiKey, body } = buildChatPayload();
  if (!body.message) return;
  createMsgBubble("user", body.message);
  $("input").value = "";
  setSending(true);
  setStatus("Đang gọi /api/agent/chat...");
  try {
    const res = await fetch("/api/agent/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${apiKey}` },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) {
      createMsgBubble("error", `Lỗi ${res.status}: ${data.message || JSON.stringify(data)}`);
      markNewLog(true);
      setStatus(`Lỗi ${res.status}`);
      return;
    }
    const ref = createMsgBubble("assistant", data.reply || "");
    attachMeta(ref, data);
    markNewLog(false);
    setStatus(`Sync xong · ${data.usage?.total_tokens ?? 0} tokens`);
  } catch (err) {
    createMsgBubble("error", `Lỗi kết nối: ${err}`);
    markNewLog(true);
    setStatus("Lỗi kết nối");
  } finally {
    setSending(false);
  }
}

export async function sendStream() {
  if (state.isSendingRequest) return;
  const { apiKey, body } = buildChatPayload();
  if (!body.message) return;
  createMsgBubble("user", body.message);
  $("input").value = "";
  setSending(true, true);
  setStatus("Đang chờ phản hồi SSE...");

  //- tạo bubble chờ phản hồi sse kèm bộ đếm thời gian thực
  const ref = createMsgBubble("assistant", "");
  ref.bubble.innerHTML =
    '<span class="stream-waiting">' +
    '<span class="stream-dots"><span></span><span></span><span></span></span>' +
    '<span class="stream-label">Đang định tuyến &amp; chờ LLM...</span>' +
    '<span class="stream-timer">0.0s</span>' +
    "</span>";
  const labelEl = ref.bubble.querySelector(".stream-label");
  const timerEl = ref.bubble.querySelector(".stream-timer");
  const startedAt = performance.now();
  let timerId = setInterval(() => {
    if (!timerEl || !timerEl.isConnected) return;
    const sec = ((performance.now() - startedAt) / 1000).toFixed(1);
    timerEl.textContent = `${sec}s`;
  }, 100);
  const stopTimer = () => {
    if (timerId !== null) {
      clearInterval(timerId);
      timerId = null;
    }
  };

  const controller = new AbortController();
  state.activeStreamController = controller;
  let hasFirstDelta = false;
  let hasDoneEvent = false;
  let rawText = "";

  try {
    const res = await fetch("/api/agent/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${apiKey}` },
      body: JSON.stringify(body),
      signal: controller.signal,
    });
    if (!res.ok) {
      stopTimer();
      ref.wrap.className = "msg error";
      ref.bubble.textContent = `Lỗi ${res.status}: ${await res.text()}`;
      markNewLog(true);
      setStatus(`Lỗi ${res.status}`);
      return;
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    let traceId = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const blocks = buf.split("\n\n");
      buf = blocks.pop() || "";
      for (const block of blocks) {
        let evName = "message";
        let dataLine = "";
        for (const line of block.split("\n")) {
          if (line.startsWith("event: ")) evName = line.slice(7).trim();
          if (line.startsWith("data: ")) dataLine = line.slice(6).trim();
        }
        if (!dataLine) continue;
        const data = JSON.parse(dataLine);
        if (evName === "meta") {
          traceId = data.trace_id || "";
          if (!hasFirstDelta && labelEl && labelEl.isConnected) {
            labelEl.textContent = "Đang chờ LLM trả token đầu tiên...";
          }
          setStatus(`SSE đã kết nối · ${(traceId || "").slice(0, 8)}`);
        }
        if (evName === "delta") {
          if (!hasFirstDelta) {
            hasFirstDelta = true;
            stopTimer();
            ref.bubble.textContent = "";
            ref.bubble.classList.add("streaming");
            setStatus("Đang nhận stream...");
          }
          rawText += data.delta || "";
          renderMarkdown(ref.bubble, rawText);
          $("messages").scrollTop = $("messages").scrollHeight;
        }
        if (evName === "error") {
          stopTimer();
          ref.bubble.classList.remove("streaming");
          ref.wrap.className = "msg error";
          ref.bubble.textContent = rawText
            ? `${rawText}\n[LỖI STREAM] ${data.message || "unknown"}`
            : `[LỖI STREAM] ${data.message || "unknown"}`;
          markNewLog(true);
          setStatus("Lỗi stream");
        }
        if (evName === "done") {
          hasDoneEvent = true;
          stopTimer();
          ref.bubble.classList.remove("streaming");
          renderMarkdown(ref.bubble, hasFirstDelta ? rawText : (data.reply || "(không có nội dung phản hồi)"));
          attachMeta(ref, { ...data, trace_id: data.trace_id || traceId });
          markNewLog(false);
          setStatus(`SSE xong · ${data.usage?.total_tokens ?? 0} tokens`);
        }
      }
    }
    if (!hasDoneEvent && !hasFirstDelta) {
      stopTimer();
      ref.bubble.textContent = "(kết nối SSE đóng trước khi có phản hồi)";
    }
  } catch (err) {
    stopTimer();
    ref.bubble.classList.remove("streaming");
    if (err && err.name === "AbortError") {
      ref.bubble.textContent = rawText ? `${rawText}\n[Đã dừng stream]` : "[Đã dừng chờ phản hồi SSE]";
      setStatus("Đã dừng stream");
    } else {
      ref.wrap.className = "msg error";
      ref.bubble.textContent = `Lỗi stream: ${err}`;
      markNewLog(true);
      setStatus("Lỗi kết nối stream");
    }
  } finally {
    stopTimer();
    ref.bubble.classList.remove("streaming");
    if (state.activeStreamController === controller) state.activeStreamController = null;
    setSending(false, false);
  }
}

