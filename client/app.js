import { bindEvents } from "./js/events.js";
import { loadMemories } from "./js/memory.js";
import { renderComposerState, renderMessages } from "./js/messages.js";
import {
  applyAppearance,
  loadTemplates,
  loadUpdateStatus,
  loadVoiceStatus,
} from "./js/modals.js";
import {
  loadHealth,
  loadQuotas,
  loadThreads,
  renderSidebarList,
  renderTopbar,
  restoreThreadDraft,
  selectThread,
  syncLocalHistory,
  updateSidebarTabUi,
} from "./js/sidebar.js";
import { markThreadRead, state, updateAppUnreadBadge } from "./js/state.js";
import { closeThreadNotifications } from "./js/notifications.js";
import { bindTeamGraphEvents } from "./js/team_graph.js";
import { connectWebSocket } from "./js/ws.js";

// ------------------------------------------------------------------
// Boot
// ------------------------------------------------------------------
async function init() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
    navigator.serviceWorker.addEventListener("message", (event) => {
      const d = event.data || {};
      if (d.type === "relay_focus_thread" && d.thread_id) {
        if (!state.activeThread || state.activeThread.id !== d.thread_id) {
          selectThread(d.thread_id);
        }
      }
    });
  }
  applyAppearance(state.theme, state.fontSize);
  updateAppUnreadBadge();
  bindEvents();
  bindTeamGraphEvents();
  if (!state.activeThread) {
    restoreThreadDraft("__new__");
  }
  connectWebSocket();
  renderTopbar();
  renderComposerState();
  renderMessages();
  await Promise.all([loadHealth(), loadThreads(), loadQuotas(false), loadUpdateStatus(true), loadTemplates(), loadVoiceStatus(), loadMemories()]);
  updateSidebarTabUi();
  renderTopbar();
  renderComposerState();
  if (!state.activeThread) renderMessages();
  syncLocalHistory(false);
  setInterval(() => {
    if (!document.hidden) loadQuotas(false);
  }, 120000);
}

// Re-render math formulas once deferred KaTeX script finishes loading
window.addEventListener("load", () => {
  if (state.messages && state.messages.length) {
    renderMessages(false);
  }
});

// Clear unread indicator & lingering OS notification ONLY for the currently open thread when user returns to Relay window
const _clearActiveUnreadOnReturn = () => {
  if (!document.hidden && state.activeThread) {
    closeThreadNotifications(state.activeThread.id);
    if (state.unreadThreadIds.has(state.activeThread.id)) {
      markThreadRead(state.activeThread.id);
      renderSidebarList();
    }
  }
};
window.addEventListener("focus", _clearActiveUnreadOnReturn);
document.addEventListener("visibilitychange", _clearActiveUnreadOnReturn);

init();
