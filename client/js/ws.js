import { apiFetch } from "./api.js";
import { renderAutopilotPlanCard, showAutopilotNotification, updateAutopilotLiveActivity } from "./autopilot.js";
import { flushIdleQueuedThreads, flushNextQueuedMessage } from "./chat_tools.js";
import { sendMessage } from "./composer.js";
import { loadMemories } from "./memory.js";
import {
  renderMessages,
  scheduleStreamingMessageDom,
  updateRunningUi,
  updateStreamingToolsDom,
  updateSwitchNotice,
} from "./messages.js";
import { refreshDiff } from "./modals.js";
import { renderScheduledTasksHost } from "./multi_schedule.js";
import {
  closeTrackedNotification,
  renderPendingApprovals,
  showApprovalNotification,
  showReplyNotification,
} from "./notifications.js";
import { updatePcBridgeUi } from "./remote.js";
import {
  loadQuotas,
  renderSidebarList,
  renderTopbar,
  upsertThreadInList,
} from "./sidebar.js";
import { getProviderMeta, markThreadUnread, state } from "./state.js";
import { handleTeamWsEvent } from "./team_graph.js";

// ------------------------------------------------------------------
// WebSocket Real-time Connection
// ------------------------------------------------------------------
let _wsHasConnectedOnce = false;
let _wsNeedsResync = false;
let _wsDisconnectedAtMs = 0;

async function _resyncActiveThreadAfterWake() {
  const tid = state.activeThread?.id;
  if (!tid) return;
  try {
    const data = await apiFetch(`/api/threads/${tid}`);
    if (state.activeThread?.id !== tid) return;
    if (data.thread) {
      state.activeThread = data.thread;
      upsertThreadInList(data.thread);
    }
    if (Array.isArray(data.messages)) {
      state.messages = data.messages;
    }
    if (data.is_running) state.activeThreadIds.add(tid);
    else state.activeThreadIds.delete(tid);
    renderMessages(false);
    renderTopbar();
    renderSidebarList();
    updateRunningUi();
  } catch (_e) {}
}

function _setWsDisconnectedBanner(disconnected) {
  if (typeof document === "undefined") return;
  let el = document.getElementById("wsDisconnectBanner");
  if (!disconnected) {
    if (el) el.remove();
    return;
  }
  if (!el) {
    el = document.createElement("div");
    el.id = "wsDisconnectBanner";
    el.style.cssText =
      "position:fixed;top:10px;left:50%;transform:translateX(-50%);z-index:9999;" +
      "background:#7c2d12;color:#ffedd5;border:1px solid #ea580c;border-radius:999px;" +
      "padding:6px 14px;font-size:12px;font-weight:600;box-shadow:0 6px 20px rgba(0,0,0,0.45);";
    el.textContent = "⚡ Sunucu bağlantısı koptu — yeniden bağlanılıyor...";
    document.body.appendChild(el);
  }
}

export function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws`);
  state.ws = ws;

  ws.onopen = () => {
    _setWsDisconnectedBanner(false);
  };

  ws.onmessage = (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      handleWsEvent(msg);
    } catch (_e) {
      // ignore malformed
    }
  };

  ws.onclose = async () => {
    if (_wsHasConnectedOnce) {
      _wsNeedsResync = true;
      if (!_wsDisconnectedAtMs) _wsDisconnectedAtMs = Date.now();
      _setWsDisconnectedBanner(true);
    }
    // Check if PIN session expired (HTTP 401) -> redirect cleanly to login instead of infinite WS retry
    try {
      const probeOpts = { cache: "no-store" };
      if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
        probeOpts.signal = AbortSignal.timeout(4000);
      }
      const probe = await fetch("/api/threads?limit=1", probeOpts);
      if (probe.status === 401) {
        location.reload();
        return;
      }
    } catch (_e) {}
    setTimeout(connectWebSocket, 2000);
  };
}

// Re-sync active thread when mobile/PWA wakes up from lock screen or background tab
if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && state.activeThread) {
      if (_wsNeedsResync || state.activeThreadIds.has(state.activeThread.id)) {
        _wsNeedsResync = false;
        _resyncActiveThreadAfterWake();
      }
    }
  });
}

async function _notifyFinishedThreadAfterReconnect(tid, disconnectedAtMs) {
  try {
    const data = await apiFetch(`/api/threads/${tid}?limit=5`);
    const msgs = Array.isArray(data.messages) ? data.messages : [];
    const lastMsg = msgs.length ? msgs[msgs.length - 1] : null;
    if (!lastMsg || lastMsg.role !== "assistant" || !String(lastMsg.content || "").trim()) return;
    // Skip cancelled/error placeholders or stale messages created before disconnect
    if (String(lastMsg.content).includes("iptal edildi")) return;
    if (disconnectedAtMs && Number(lastMsg.created_at || 0) < disconnectedAtMs - 5000) return;
    if (data.thread) upsertThreadInList(data.thread);
    const isViewingNow =
      state.activeThread &&
      state.activeThread.id === tid &&
      !document.hidden &&
      document.hasFocus();
    if (!isViewingNow) {
      markThreadUnread(tid);
      renderSidebarList();
      showReplyNotification({
        thread_id: tid,
        thread: data.thread,
        message: lastMsg,
      });
    }
  } catch (_e) {}
}

export function handleWsEvent(ev) {
  if (ev.type === "connected") {
    const wasReconnecting = _wsHasConnectedOnce && _wsNeedsResync;
    const prevActiveIds = new Set(state.activeThreadIds);
    const disconnectedAt = _wsDisconnectedAtMs;
    _wsHasConnectedOnce = true;
    _wsNeedsResync = false;
    _wsDisconnectedAtMs = 0;
    if (typeof ev.is_local === "boolean") {
      state.isLocalClient = ev.is_local;
    }
    state.activeThreadIds = new Set(ev.active_thread_ids || []);
    if (ev.bridge) updatePcBridgeUi(ev.bridge);
    updateRunningUi();
    // Restore any pending approval cards after page refresh / WS reconnect
    if (Array.isArray(ev.pending_approvals)) {
      for (const apEv of ev.pending_approvals) {
        if (apEv && apEv.approval && apEv.approval.id) {
          handleWsEvent(apEv);
        }
      }
    }
    // Flush any persisted queued messages for threads that are now idle (e.g. finished while tab was closed)
    setTimeout(() => {
      flushIdleQueuedThreads(sendMessage);
    }, 300);
    if (wasReconnecting) {
      // Recover notifications for any thread that finished while WS was disconnected
      for (const oldTid of prevActiveIds) {
        if (!state.activeThreadIds.has(oldTid)) {
          _notifyFinishedThreadAfterReconnect(oldTid, disconnectedAt);
        }
      }
      if (state.activeThread) {
        _resyncActiveThreadAfterWake();
      }
    }
    return;
  }

  if (ev.type === "pc_bridge_status") {
    if (ev.bridge) updatePcBridgeUi(ev.bridge);
    return;
  }

  if (ev.type === "team_run_started" || ev.type === "team_node_updated" || ev.type === "team_run_finished") {
    handleTeamWsEvent(ev);
    return;
  }

  if (ev.type === "multi_turn_started") {
    state.activeThreadIds.add(ev.thread.id);
    upsertThreadInList(ev.thread);
    if (state.activeThread && state.activeThread.id === ev.thread.id) {
      state.activeThread = ev.thread;
      // Remove any optimistic placeholder messages before inserting real DB messages
      state.messages = state.messages.filter((m) => !m._optimistic);
      if (ev.user_message && !state.messages.find((m) => m.id === ev.user_message.id)) {
        state.messages.push(ev.user_message);
      }
      for (const am of ev.assistant_messages || []) {
        if (am && !state.messages.find((m) => m.id === am.id)) {
          state.messages.push(am);
        }
      }
      renderMessages(true);
      renderTopbar();
    }
    renderSidebarList();
    updateRunningUi();
    return;
  }

  if (ev.type === "multi_turn_finished") {
    state.activeThreadIds.delete(ev.thread_id);
    if (ev.thread) upsertThreadInList(ev.thread);
    const isViewingNow =
      state.activeThread &&
      state.activeThread.id === ev.thread_id &&
      !document.hidden &&
      document.hasFocus();
    if (!isViewingNow && ev.thread_id) {
      markThreadUnread(ev.thread_id);
    }
    if (state.activeThread && state.activeThread.id === ev.thread_id) {
      if (ev.thread) state.activeThread = ev.thread;
      if (ev.cancelled) {
        _resyncActiveThreadAfterWake();
      } else {
        renderMessages(false);
        renderTopbar();
      }
      loadQuotas(true);
    }
    renderSidebarList();
    updateRunningUi();
    return;
  }

  if (ev.type === "scheduled_task_updated") {
    if (ev.task) {
      const idx = state.scheduledTasks.findIndex((t) => t.id === ev.task.id);
      if (ev.task.status === "pending" || ev.task.status === "running") {
        if (idx >= 0) state.scheduledTasks[idx] = ev.task;
        else state.scheduledTasks.push(ev.task);
      } else if (idx >= 0) {
        state.scheduledTasks.splice(idx, 1);
      }
      renderScheduledTasksHost();
    }
    return;
  }

  if (ev.type === "scheduled_task_deleted") {
    state.scheduledTasks = state.scheduledTasks.filter((t) => t.id !== ev.schedule_id);
    renderScheduledTasksHost();
    return;
  }

  if (ev.type === "turn_started") {
    state.activeThreadIds.add(ev.thread.id);
    upsertThreadInList(ev.thread);
    if (state.activeThread && state.activeThread.id === ev.thread.id) {
      state.activeThread = ev.thread;
      // Replace optimistic placeholders cleanly with real persisted messages
      state.messages = state.messages.filter((m) => !m._optimistic);
      if (!state.messages.find((m) => m.id === ev.user_message.id)) {
        state.messages.push(ev.user_message);
      }
      if (!state.messages.find((m) => m.id === ev.assistant_message.id)) {
        state.messages.push(ev.assistant_message);
      }
      if (state.autopilotPlan && state.autopilotPlan.status === "running") {
        const provLbl = getProviderMeta(ev.assistant_message?.provider || state.selectedProvider, state.selectedMode).label;
        state.autopilotPhaseStartedAt = Date.now();
        updateAutopilotLiveActivity(`🧠 ${provLbl} düşünüyor ve adımı hazırlıyor...`);
      }
      renderMessages(true);
      renderTopbar();
    }
    renderSidebarList();
    updateRunningUi();
    return;
  }

  if (ev.type === "message_delta") {
    if (state.activeThread && state.activeThread.id === ev.thread_id) {
      const target = state.messages.find((m) => m.id === ev.message_id);
      if (target) {
        const curLen = (target.content || "").length;
        if (typeof ev.offset === "number") {
          if (curLen === ev.offset) {
            target.content = (target.content || "") + ev.delta;
          } else if (curLen < ev.offset) {
            // Missed earlier chunks (e.g. reconnect/refresh mid-stream) -> hydrate full text from server!
            if (!state._hydratingStreamId) {
              state._hydratingStreamId = ev.message_id;
              apiFetch(`/api/threads/${ev.thread_id}`)
                .then((d) => {
                  const fresh = (d.messages || []).find((m) => m.id === ev.message_id);
                  if (fresh && fresh.content && state.activeThread?.id === ev.thread_id) {
                    const t2 = state.messages.find((m) => m.id === ev.message_id);
                    if (t2) {
                      t2.content = fresh.content;
                      scheduleStreamingMessageDom(t2);
                    }
                  }
                })
                .catch(() => {})
                .finally(() => {
                  state._hydratingStreamId = null;
                });
            }
            return;
          } else {
            // Already hydrated past this offset -> skip duplicate delta
            return;
          }
        } else {
          target.content = (target.content || "") + ev.delta;
        }
        scheduleStreamingMessageDom(target);
        if (state.autopilotPlan && state.autopilotPlan.status === "running") {
          const provLbl = getProviderMeta(ev.provider || target.provider || "codex", state.selectedMode).label;
          updateAutopilotLiveActivity(`✍️ ${provLbl} yanıt yazıyor (${target.content.length} karakter)...`);
        }
      }
    }
    return;
  }

  if (ev.type === "message_reset") {
    if (state.activeThread && state.activeThread.id === ev.thread_id) {
      const target = state.messages.find((m) => m.id === ev.message_id);
      if (target) {
        target.content = "";
        scheduleStreamingMessageDom(target);
      }
    }
    return;
  }

  if (ev.type === "approval_request") {
    const req = ev.approval;
    if (req && !state.pendingApprovals.find((a) => a.id === req.id)) {
      state.pendingApprovals.push({
        ...req,
        thread_id: ev.thread_id,
        thread_title: ev.thread_title || "Relay",
        provider: ev.provider || "codex",
      });
      renderPendingApprovals();
      showApprovalNotification(ev);
    }
    return;
  }

  if (ev.type === "approval_resolved") {
    state.pendingApprovals = state.pendingApprovals.filter((a) => a.id !== ev.approval_id);
    closeTrackedNotification(`approval-${ev.approval_id}`);
    renderPendingApprovals();
    return;
  }

  if (ev.type === "tool_event") {
    if (state.activeThread && state.activeThread.id === ev.thread_id) {
      const target = state.messages.find((m) => m.id === ev.message_id);
      if (target) {
        target.tool_events = target.tool_events || [];
        let updatedTool = false;
        if (ev.tool?.update_last && target.tool_events.length) {
          if (ev.tool.item_id) {
            for (let ti = target.tool_events.length - 1; ti >= 0; ti--) {
              if (target.tool_events[ti].item_id === ev.tool.item_id) {
                target.tool_events[ti] = ev.tool;
                updatedTool = true;
                break;
              }
            }
          } else if (target.tool_events[target.tool_events.length - 1].name === ev.tool.name) {
            target.tool_events[target.tool_events.length - 1] = ev.tool;
            updatedTool = true;
          }
        }
        if (!updatedTool) {
          target.tool_events.push(ev.tool);
        }
        updateStreamingToolsDom(target);
        if (state.autopilotPlan && state.autopilotPlan.status === "running") {
          const provLbl = getProviderMeta(ev.provider || target.provider || "codex", state.selectedMode).label;
          const tName = ev.tool?.name || "araç";
          const tSum = ev.tool?.summary ? ` — ${String(ev.tool.summary).slice(0, 75)}` : "";
          updateAutopilotLiveActivity(`⚡ ${provLbl} araç çalıştırıyor: ${tName}${tSum}`);
        }
      }
    }
    return;
  }

  if (ev.type === "thread_compacted") {
    if (ev.thread) {
      upsertThreadInList(ev.thread);
    }
    if (state.activeThread && ev.thread && state.activeThread.id === ev.thread.id) {
      state.activeThread = ev.thread;
      if (ev.system_message && !state.messages.find((m) => m.id === ev.system_message.id)) {
        state.messages.push(ev.system_message);
      }
      renderMessages(true);
      renderTopbar();
      updateSwitchNotice();
    }
    renderSidebarList();
    return;
  }

  if (ev.type === "turn_completed") {
    if (state._streamPendingMsgs && ev.message?.id) {
      state._streamPendingMsgs.delete(ev.message.id);
    }
    if (state._streamRenderTimer && (!state._streamPendingMsgs || state._streamPendingMsgs.size === 0)) {
      clearTimeout(state._streamRenderTimer);
      state._streamRenderTimer = null;
      state._streamPendingMsg = null;
    }
    if (!ev.multi_still_running) {
      state.activeThreadIds.delete(ev.thread_id);
    }
    if (ev.thread) {
      upsertThreadInList(ev.thread);
    }
    const isViewingCompleted =
      state.activeThread &&
      state.activeThread.id === ev.thread_id &&
      !document.hidden &&
      document.hasFocus();
    if (!isViewingCompleted && ev.thread_id && !ev.cancelled) {
      markThreadUnread(ev.thread_id);
    }
    if (state.activeThread && state.activeThread.id === ev.thread_id) {
      const sc = document.getElementById("messagesScroll");
      const wasNearBottom =
        !sc || sc.scrollHeight - sc.scrollTop - sc.clientHeight < 280;
      const prevScrollTop = sc ? sc.scrollTop : 0;

      if (ev.thread) state.activeThread = ev.thread;
      if (ev.message) {
        const idx = state.messages.findIndex((m) => m.id === ev.message.id);
        if (idx >= 0) state.messages[idx] = ev.message;
        else state.messages.push(ev.message);
      }
      renderMessages(wasNearBottom);
      if (!wasNearBottom && sc) {
        sc.scrollTop = prevScrollTop;
        state._lastMsgScrollTop = prevScrollTop;
      }
      renderTopbar();
      updateSwitchNotice();
      loadQuotas(true);
      if (state.activeThread.mode === "agent") {
        refreshDiff();
      }
    }
    if (!ev.cancelled) {
      showReplyNotification(ev);
    }
    renderSidebarList();
    updateRunningUi();
    if (!ev.multi_still_running && !ev.cancelled && ev.thread_id) {
      flushNextQueuedMessage(ev.thread_id, sendMessage);
    }
    return;
  }

  if (ev.type === "memory_saved") {
    loadMemories();
    return;
  }

  if (ev.type === "autopilot_plan_updated") {
    if (ev.plan && state.activeThread && ev.plan.thread_id === state.activeThread.id) {
      state.autopilotPlan = ev.plan;
      if (ev.plan.status === "running") {
        if (!state.autopilotPhaseStartedAt) state.autopilotPhaseStartedAt = Date.now();
        if (ev.plan.status_note) state.autopilotLiveActivity = ev.plan.status_note;
      } else {
        state.autopilotPhaseStartedAt = null;
      }
      renderAutopilotPlanCard();
      loadQuotas(false);
    }
    return;
  }

  if (ev.type === "autopilot_waiting_quota") {
    if (ev.plan && state.activeThread && ev.plan.thread_id === state.activeThread.id) {
      state.autopilotPlan = ev.plan;
      renderAutopilotPlanCard();
      loadQuotas(true);
    }
    showAutopilotNotification(
      "⏳ Relay Otopilot • Kota Bekleniyor",
      ev.plan?.status_note || "5 saatlik kota eşiğine ulaşıldı, yenilenmesi bekleniyor.",
      ev.plan?.thread_id
    );
    return;
  }

  if (ev.type === "autopilot_completed") {
    const apTid = ev.plan?.thread_id;
    const isViewingAp =
      state.activeThread &&
      state.activeThread.id === apTid &&
      !document.hidden &&
      document.hasFocus();
    if (!isViewingAp && apTid) {
      markThreadUnread(apTid);
      renderSidebarList();
    }
    if (ev.plan && state.activeThread && ev.plan.thread_id === state.activeThread.id) {
      state.autopilotPlan = ev.plan;
      if (ev.system_message && !state.messages.find((m) => m.id === ev.system_message.id)) {
        state.messages.push(ev.system_message);
        renderMessages(true);
      }
      renderAutopilotPlanCard();
      loadQuotas(true);
    }
    showAutopilotNotification(
      "✅ Relay Otopilot • Plan Tamamlandı",
      ev.plan?.goal ? String(ev.plan.goal).slice(0, 110) : "Tüm fazlar başarıyla tamamlandı.",
      ev.plan?.thread_id
    );
  }
}
