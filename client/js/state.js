export const PROVIDER_META_CHAT = {
  gemini: { label: "Gemini", short: "G", icon: "✦" },
  claude: { label: "Claude", short: "C", icon: "◈" },
  codex: { label: "ChatGPT", short: "GPT", icon: "◉" },
};

export const PROVIDER_META_AGENT = {
  gemini: { label: "Gemini Agent", short: "G", icon: "⚡" },
  claude: { label: "Claude Agent", short: "C", icon: "⚡" },
  codex: { label: "Codex Agent", short: "Codex", icon: "⚡" },
};

export const EFFORT_LABELS = {
  low: "🧠 Düşük",
  medium: "🧠 Orta",
  high: "🧠 Yüksek",
  xhigh: "🧠 Çok Yüksek",
  max: "🧠 Maksimum",
  ultra: "🧠 Ultra",
  persistent: "🧠 Kesintisiz",
};

export const STRATEGY_LABELS = {
  full: "Tam Geçmiş Aktarımı",
  smart: "Akıllı Bağlam Devri (Özet + Son 3 + Dosyalar)",
  delta_full: "Delta Aktarımı (Sadece Aradaki Fark Mesajları)",
  delta_smart: "Akıllı Delta Aktarımı (Sıkıştırılmış Fark + Son Mesajlar)",
  compacted: "Sıkıştırılmış Bağlam (/compact • Temiz Oturum)",
  native_resume: "Yerel Oturum (--resume • 0 Ek Geçmiş Tokenı)",
};

export function getProviderMeta(provider, mode = "chat") {
  const table = mode === "agent" ? PROVIDER_META_AGENT : PROVIDER_META_CHAT;
  return table[provider] || { label: provider || "AI", short: provider || "AI", icon: "✦" };
}

export const state = {
  sidebarView: "chats", // "chats" | "projects"
  threads: [],
  projects: [],
  expandedProjects: new Set(), // Projects start collapsed on app load!
  pendingApprovals: [], // Live interactive approval requests from Codex app-server
  projectsSectionCollapsed: false,
  templates: [],
  editingProjectId: null,
  movingThreadId: null,
  voiceRecognition: null,
  voiceRecorder: null,
  voiceStream: null,
  voiceActive: false,
  voiceStarting: false,
  voiceTranscribing: false,
  voiceJob: null, // active recording/transcribing job: { blob, threadId, threadKey, selection, initialValue }
  voiceFailed: [], // queued failed/empty voice jobs preserved until retried or dismissed
  voiceDictionary: [], // personal voice dictionary terms
  whisperAvailable: false,
  voiceGpuAvailable: false,
  compactThreshold: Number(localStorage.getItem("aihub_compact_threshold") || 80000),
  notifyEnabled: localStorage.getItem("relay_notify_enabled") !== "0",
  theme: localStorage.getItem("aihub_theme") || "charcoal",
  fontSize: localStorage.getItem("aihub_fontsize") || "md",
  activeThread: null,
  messages: [],
  activeThreadIds: new Set(),
  unreadThreadIds: new Set(JSON.parse(localStorage.getItem("relay_unread_threads") || "[]")),
  selectedProvider: "gemini",
  selectedModel: null,
  selectedEffort: null,
  providerPrefs: {}, // provider -> { model, effort }
  catalogs: {}, // provider -> { default_model, default_effort, models: [...] }
  selectedMode: "chat", // "chat" when in Sohbetler, "agent" when in Projeler
  selectedStrategy: "auto",
  approvalPolicy: localStorage.getItem("relay_approval_policy") || "auto", // "ask" | "auto" | "full"
  selectedProjectPath: null,
  selectedProjectName: null,
  folderPickerIntent: "bind", // "bind" | "new_project"
  providersHealth: [],
  quotas: null,
  activePlugin: "raw", // "raw" | "markitdown" | "docling"
  pendingAttachments: [],
  draftsByThread: {}, // threadKey ("__new__" | threadId) -> { text: string, attachments: [] }
  collapsedMsgIds: new Set(),
  expandedMsgIds: new Set(),
  visibleMessageCount: 15,
  sidebarVisibleRecent: 40,
  _loadingOlderMessages: false,
  _suppressScrollLoadUntil: 0,
  _lastMsgScrollTop: 0,
  _streamRenderTimer: null,
  _streamPendingMsg: null,
  diffOpen: false,
  overviewOpen: localStorage.getItem("relay_overview_open") === "1",
  overviewShowAllUploads: false,
  overviewShowAllSteps: false,
  folderBrowserCurrent: "",
  autopilotMode: false,
  autopilotOrder: JSON.parse(localStorage.getItem("relay_autopilot_order") || '["codex","gemini","claude"]'),
  autopilotQuotaThreshold: Number(localStorage.getItem("relay_autopilot_quota_pct") || 10),
  autopilotQuotaPolicy: localStorage.getItem("relay_autopilot_quota_policy") || "handoff",
  autopilotCrossReview: localStorage.getItem("relay_autopilot_cross_review") !== "0",
  autopilotPlannerProvider: localStorage.getItem("relay_ap_planner_prov") || "auto",
  autopilotPlannerModel: localStorage.getItem("relay_ap_planner_model") || "",
  autopilotPlannerEffort: localStorage.getItem("relay_ap_planner_effort") || "",
  autopilotPlan: null,
  autopilotModalOpen: false,
  autopilotLiveActivity: "",
  autopilotPhaseStartedAt: null,
  _autopilotTickTimer: null,
  autopilotCollapsed: false,
  autopilotPlanning: false,
  multiSendMode: false,
  multiSendProviders: ["gemini", "claude", "codex"],
  scheduleMode: false,
  scheduledTasks: [],
  messageQueueByThread: {},
  interruptedAutopilotPlans: [],
  chatSearchOpen: false,
  chatSearchQuery: "",
  chatSearchMatches: [],
  chatSearchIndex: -1,
  chatSearchStarredOnly: false,
  referencedThreads: [],
  memories: [],
  memorySettings: { shared_memory_enabled: true, auto_cross_thread_recall: true },
  memoryFilterScope: "all",
  ws: null,
};

// ------------------------------------------------------------------
// Helpers & Safe Markdown Renderer
// ------------------------------------------------------------------
const _BASE_DOC_TITLE = "Relay — Gemini • Claude • ChatGPT";

export function updateAppUnreadBadge() {
  const count = state.unreadThreadIds.size;
  if (typeof document !== "undefined") {
    document.title = count > 0 ? `(${count}) ${_BASE_DOC_TITLE}` : _BASE_DOC_TITLE;
  }
  if (typeof navigator !== "undefined") {
    try {
      if (count > 0 && typeof navigator.setAppBadge === "function") {
        navigator.setAppBadge(count).catch(() => {});
      } else if (count === 0 && typeof navigator.clearAppBadge === "function") {
        navigator.clearAppBadge().catch(() => {});
      }
    } catch (_e) {}
  }
}

export function persistUnreadThreads() {
  try {
    localStorage.setItem("relay_unread_threads", JSON.stringify([...state.unreadThreadIds]));
  } catch (_e) {}
  updateAppUnreadBadge();
}

export function markThreadUnread(threadId) {
  if (!threadId) return;
  if (!state.unreadThreadIds.has(threadId)) {
    state.unreadThreadIds.add(threadId);
    persistUnreadThreads();
  } else {
    updateAppUnreadBadge();
  }
}

export function markThreadRead(threadId) {
  if (!threadId) return;
  if (state.unreadThreadIds.delete(threadId)) {
    persistUnreadThreads();
  } else {
    updateAppUnreadBadge();
  }
}

export function pruneUnreadThreads(validThreadIds) {
  if (!validThreadIds) return;
  let changed = false;
  for (const tid of Array.from(state.unreadThreadIds)) {
    if (!validThreadIds.has(tid)) {
      state.unreadThreadIds.delete(tid);
      changed = true;
    }
  }
  if (changed) persistUnreadThreads();
  else updateAppUnreadBadge();
}

export function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function formatTime(ms) {
  if (!ms) return "";
  const d = new Date(ms);
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  return sameDay
    ? d.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString("tr-TR", { day: "2-digit", month: "short" });
}

// ------------------------------------------------------------------
// Attachments + MarkItDown / Docling Plugin Helpers
// ------------------------------------------------------------------
export function formatBytes(bytes) {
  if (!bytes) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function formatDurationTr(ms) {
  if (typeof ms !== "number" || !Number.isFinite(ms) || ms < 0) return "";
  const totalSec = Math.max(1, Math.round(ms / 1000));
  if (totalSec < 60) return `${totalSec} sn çalıştı`;
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return secs > 0 ? `${mins} dk ${secs} sn çalıştı` : `${mins} dk çalıştı`;
}
