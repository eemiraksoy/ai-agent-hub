import { apiFetch, syncModelAndEffortForProvider } from "./api.js";
import { loadThreadAutopilotPlan, renderAutopilotConfigBar } from "./autopilot.js";
import {
  closeChatSearch,
  renderInterruptedAutopilotBanner,
  renderMessageQueueBar,
  renderPinnedMessagesBar,
} from "./chat_tools.js";
import { renderPendingAttachments } from "./composer.js";
import { renderComposerState, renderMessages, updateRunningUi } from "./messages.js";
import { closeDiffDrawer, refreshDiff } from "./modals.js";
import { loadScheduledTasks } from "./multi_schedule.js";
import { escapeHtml, markThreadRead, state } from "./state.js";

export function upsertThreadInList(thread) {
  const idx = state.threads.findIndex((t) => t.id === thread.id);
  if (idx >= 0) state.threads.splice(idx, 1);
  state.threads.unshift(thread);
}

// ------------------------------------------------------------------
// Data Loading
// ------------------------------------------------------------------
export async function loadHealth() {
  const data = await apiFetch("/api/providers/health");
  state.providersHealth = data.providers || [];
  if (data.catalogs) {
    state.catalogs = data.catalogs;
  } else {
    for (const p of state.providersHealth) {
      if (p.catalog) state.catalogs[p.provider] = p.catalog;
    }
  }
  syncModelAndEffortForProvider(
    state.selectedProvider,
    state.selectedModel,
    state.selectedEffort
  );
  renderHealthStrip();
  renderAutopilotConfigBar();
}

export function formatResetTime(isoStr, isWeekly = false) {
  if (!isoStr) return "—";
  const target = new Date(isoStr);
  if (Number.isNaN(target.getTime())) return "—";
  const diffMs = target.getTime() - Date.now();
  if (diffMs <= 0) return "Yenilendi";

  const totalMins = Math.floor(diffMs / 60000);
  const days = Math.floor(totalMins / 1440);
  const hours = Math.floor((totalMins % 1440) / 60);
  const mins = totalMins % 60;

  const hhmm = target.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" });
  if (isWeekly || days >= 1) {
    const ddmm = target.toLocaleDateString("tr-TR", { day: "2-digit", month: "short" });
    return `${ddmm} ${hhmm}`;
  }
  const rel = hours > 0 ? `${hours}s ${mins}dk` : `${mins}dk`;
  return `${hhmm} (${rel})`;
}

export function pctLevelClass(pct) {
  if (pct == null) return "good";
  if (pct <= 20) return "low";
  if (pct <= 50) return "mid";
  return "good";
}

export async function loadQuotas(force = false) {
  try {
    const url = force ? "/api/quotas?force=1" : "/api/quotas";
    state.quotas = await apiFetch(url);
    renderQuotas();
  } catch (_e) {
    // keep previous quota state on transient error
  }
}

export function renderQuotas() {
  const container = document.getElementById("quotaRows");
  if (!container) return;
  const provMap = state.quotas?.providers;
  if (!provMap) return;

  const order = [
    { id: "gemini", label: "✦ Gemini", short: "✦" },
    { id: "claude", label: "◈ Claude", short: "◈" },
    { id: "codex", label: "◉ ChatGPT", short: "◉" },
  ];

  // Populate single-line compact quota summary for half-screen / narrow windows
  const compactSumEl = document.getElementById("quotaCompactSummary");
  if (compactSumEl) {
    compactSumEl.innerHTML = order
      .map(({ id, short }) => {
        const q = provMap[id];
        const h = q?.hourly;
        const w = q?.weekly;
        const hStr = h?.disabled ? "Kapalı" : h?.remaining_percent != null ? `%${h.remaining_percent}` : "—";
        const wStr = w?.remaining_percent != null ? `%${w.remaining_percent}` : "—";
        const hLvl = h?.disabled ? "low" : pctLevelClass(h?.remaining_percent);
        const wLvl = pctLevelClass(w?.remaining_percent);
        return `<span style="display:inline-flex;align-items:center;gap:3px;"><span>${short}</span><span class="quota-pct ${hLvl}">${hStr}</span><span style="opacity:0.45">/</span><span class="quota-pct ${wLvl}">${wStr}</span></span>`;
      })
      .join('<span style="opacity:0.35">•</span>');
  }

  container.innerHTML = order
    .map(({ id, label }) => {
      const q = provMap[id];
      const isAct = state.selectedProvider === id;
      const h = q?.hourly;
      const w = q?.weekly;

      const renderCell = (bucket, fallbackTitle, isWeekly) => {
        if (!bucket || bucket.remaining_percent == null) {
          return `<div class="quota-metric"><div class="quota-metric-top"><span style="color:var(--text-muted)">${fallbackTitle}</span><span>—</span></div><div class="quota-bar-track"></div><div class="quota-reset">Veri yok</div></div>`;
        }
        const isDisabled = Boolean(bucket.disabled);
        const pct = isDisabled ? 0 : Math.max(0, Math.min(100, bucket.remaining_percent));
        const lvl = isDisabled ? "low" : pctLevelClass(pct);
        const resetTxt = isDisabled ? "Haftalık dolu" : formatResetTime(bucket.reset_at, isWeekly);
        return `
          <div class="quota-metric" title="${fallbackTitle} Kalan: %${pct} • ${escapeHtml(resetTxt)}">
            <div class="quota-metric-top">
              <span style="color:var(--text-secondary)">${escapeHtml(bucket.window_label || fallbackTitle)}</span>
              <span class="quota-pct ${lvl}">${isDisabled ? "Kapalı" : `%${pct}`}</span>
            </div>
            <div class="quota-bar-track">
              <div class="quota-bar-fill ${lvl}" style="width:${pct}%"></div>
            </div>
            <div class="quota-reset">${isDisabled ? "⛔" : "↻"} ${escapeHtml(resetTxt)}</div>
          </div>
        `;
      };

      return `
        <div class="quota-row ${isAct ? "active" : ""}">
          <span class="ai-pill ${id}" style="justify-content:center;padding:2px 6px;">${label}</span>
          ${renderCell(h, "5s", false)}
          ${renderCell(w, "Haftalık", true)}
        </div>
      `;
    })
    .join("");
}

export async function loadThreads(query = "") {
  const url = query ? `/api/threads?q=${encodeURIComponent(query)}` : "/api/threads";
  const data = await apiFetch(url);
  state.threads = data.threads || [];
  state.projects = data.projects || [];
  state.activeThreadIds = new Set(data.active_thread_ids || []);
  state.interruptedAutopilotPlans = data.interrupted_autopilot_plans || [];
  renderSidebarList();
  renderInterruptedAutopilotBanner(selectThread);
}

export async function syncLocalHistory(showToast = false) {
  const btn = document.getElementById("btnSyncLocal");
  if (btn) btn.textContent = "⏳";
  try {
    const data = await apiFetch("/api/sync-local", { method: "POST" });
    state.threads = data.threads || [];
    state.projects = data.projects || [];
    renderSidebarList();
    if (showToast && data.stats) {
      const s = data.stats;
      btn.textContent = "✓";
      btn.title = `Senkronize edildi (+${s.threads_imported} yeni)`;
      setTimeout(() => {
        btn.textContent = "🔄";
        btn.title = "Yerel Codex / Gemini / Claude geçmişlerini senkronize et";
      }, 2200);
      return;
    }
  } catch (_e) {
    // ignore background sync errors
  }
  if (btn) btn.textContent = "🔄";
}

export function getCurrentDraftKey() {
  return state.activeThread?.id || "__new__";
}

export function saveCurrentThreadDraft() {
  const key = getCurrentDraftKey();
  const inp = document.getElementById("promptInput");
  state.draftsByThread[key] = {
    text: inp ? inp.value : "",
    attachments: Array.isArray(state.pendingAttachments) ? state.pendingAttachments : [],
  };
}

export function restoreThreadDraft(threadKey) {
  const key = threadKey || "__new__";
  const draft = state.draftsByThread[key] || { text: "", attachments: [] };
  state.pendingAttachments = Array.isArray(draft.attachments) ? draft.attachments : [];
  const inp = document.getElementById("promptInput");
  if (inp) {
    inp.value = draft.text || "";
    inp.style.height = "auto";
    const nextH = Math.min(inp.scrollHeight, 200);
    inp.style.height = nextH + "px";
    inp.style.overflowY = inp.scrollHeight > 200 ? "auto" : "hidden";
  }
  renderPendingAttachments();
}

export function getThreadAttachmentsRef(ownerKey) {
  if (getCurrentDraftKey() === ownerKey) {
    return state.pendingAttachments;
  }
  if (!state.draftsByThread[ownerKey]) {
    state.draftsByThread[ownerKey] = { text: "", attachments: [] };
  }
  return state.draftsByThread[ownerKey].attachments;
}

export function setThreadAttachments(ownerKey, list) {
  if (getCurrentDraftKey() === ownerKey) {
    state.pendingAttachments = list;
    renderPendingAttachments();
  } else {
    if (!state.draftsByThread[ownerKey]) {
      state.draftsByThread[ownerKey] = { text: "", attachments: [] };
    }
    state.draftsByThread[ownerKey].attachments = list;
  }
}

export async function selectThread(threadId) {
  saveCurrentThreadDraft();
  markThreadRead(threadId);
  const data = await apiFetch(`/api/threads/${threadId}`);
  state.activeThread = data.thread;
  state.messages = data.messages || [];
  state.visibleMessageCount = 15;
  if (data.is_running) state.activeThreadIds.add(threadId);

  const hasDiskFolder = Boolean(state.activeThread.project_path);
  const desiredMode =
    state.activeThread.mode === "agent" || state.activeThread.mode === "chat"
      ? state.activeThread.mode
      : hasDiskFolder
      ? "agent"
      : "chat";

  state.selectedProvider = state.activeThread.active_provider;
  state.selectedMode = desiredMode;
  state.selectedStrategy = state.activeThread.handoff_strategy || "auto";
  state.selectedProjectPath = state.activeThread.project_path;
  state.selectedProjectName = state.activeThread.project_name || null;

  syncModelAndEffortForProvider(
    state.selectedProvider,
    state.activeThread.active_model,
    state.activeThread.reasoning_effort
  );

  document.getElementById("composerWrap").classList.remove("hidden");
  restoreThreadDraft(threadId);
  renderSidebarList();
  renderTopbar();
  renderComposerState();
  closeChatSearch();
  renderMessages(true);
  renderPinnedMessagesBar();
  renderMessageQueueBar();
  updateRunningUi();

  if (desiredMode === "agent" && state.selectedProjectPath) {
    refreshDiff();
  } else {
    closeDiffDrawer();
  }
  loadThreadAutopilotPlan(threadId);
  loadScheduledTasks(threadId);
}

// ------------------------------------------------------------------
// Rendering
// ------------------------------------------------------------------
export function renderHealthStrip() {
  const dotsEl = document.getElementById("healthDots");
  const shortMap = { gemini: "G", claude: "C", codex: "GPT" };
  dotsEl.innerHTML = state.providersHealth
    .map((p) => {
      const cls = p.installed ? "ok" : "warn";
      const shortName = shortMap[p.provider] || p.label;
      return `<span class="dot-item" title="${escapeHtml(p.label)} (${p.installed ? "Hazır" : "Kurulu değil"})"><span class="status-dot ${cls}"></span>${escapeHtml(shortName)}</span>`;
    })
    .join("");
}

export function renderChatRowHtml(t) {
  const isActive = state.activeThread && state.activeThread.id === t.id;
  const isRunning = state.activeThreadIds.has(t.id);
  const isUnread = !isRunning && state.unreadThreadIds.has(t.id);
  const pinIcon = t.pinned ? "📌" : "📍";
  const pinTitle = t.pinned ? "Sabitlemeyi Kaldır" : "Üste Sabitle";
  const statusDot = isRunning
    ? '<span class="streaming-pulse" title="Yanıt hazırlanıyor..."></span> '
    : isUnread
    ? '<span class="unread-dot" title="Yeni okunmamış yanıt"></span> '
    : "";

  return `
    <div class="chat-row-item ${isActive ? "active" : ""} ${isUnread ? "unread" : ""}" data-tid="${escapeHtml(t.id)}" title="${escapeHtml(t.title)}">
      <div class="chat-row-title">${statusDot}${escapeHtml(t.title)}</div>
      <div class="chat-row-actions">
        <button class="row-icon-btn" data-pin-tid="${escapeHtml(t.id)}" title="${pinTitle}">${pinIcon}</button>
        <button class="row-icon-btn" data-move-tid="${escapeHtml(t.id)}" title="Projeye Ekle / Taşı">📁</button>
        <button class="row-icon-btn" data-del-tid="${escapeHtml(t.id)}" title="Sil">✕</button>
      </div>
    </div>
  `;
}

export function renderSidebarList() {
  const listEl = document.getElementById("threadList");

  const pinnedThreads = state.threads.filter((t) => t.pinned);
  const recentThreads = state.threads.filter((t) => !t.project_name && !t.project_path && !t.pinned);

  const groups = new Map();
  for (const p of state.projects) {
    groups.set(p.name.toLowerCase(), {
      id: p.id,
      name: p.name,
      path: p.path || null,
      custom_instructions: p.custom_instructions || null,
      threads: [],
    });
  }

  for (const t of state.threads) {
    if (t.project_name || t.project_path) {
      const pName = t.project_name || t.project_path.replace(/\\/g, "/").split("/").pop();
      const key = pName.toLowerCase();
      if (!groups.has(key)) {
        groups.set(key, {
          id: null,
          name: pName,
          path: t.project_path || null,
          custom_instructions: null,
          threads: [],
        });
      }
      const g = groups.get(key);
      if (!g.path && t.project_path) g.path = t.project_path;
      g.threads.push(t);
    }
  }

  const sortedGroups = [...groups.values()].sort((a, b) => {
    const aLatest = a.threads[0]?.updated_at || 0;
    const bLatest = b.threads[0]?.updated_at || 0;
    return bLatest - aLatest || a.name.localeCompare(b.name, "tr");
  });

  let html = "";

  if (pinnedThreads.length) {
    html += `<div class="sidebar-section-head" style="cursor:default;"><span>📌 Sabitlenenler</span></div>`;
    html += pinnedThreads.map((t) => renderChatRowHtml(t)).join("");
  }

  const projSecArrow = state.projectsSectionCollapsed ? "▸" : "∨";
  html += `
    <div class="sidebar-section-head" id="btnToggleProjectsSection">
      <span>Projeler ${projSecArrow}</span>
      <span style="font-size:11px;opacity:0.75;">${sortedGroups.length}</span>
    </div>
  `;

  if (!state.projectsSectionCollapsed) {
    if (!sortedGroups.length) {
      html += `<div style="padding:4px 10px 8px;font-size:12px;color:var(--text-muted);">+ Proje ile ders veya kodlama klasörü ekleyin</div>`;
    } else {
      for (const g of sortedGroups) {
        const key = g.name.toLowerCase();
        const searchActive = Boolean((document.getElementById("searchInput")?.value || "").trim());
        const collapsed = !searchActive && !state.expandedProjects.has(key);
        const folderIcon = collapsed ? "📁" : "📂";
        const instrBadge = g.custom_instructions ? ' <span title="Kalıcı talimat aktif" style="font-size:10px;opacity:0.8;">⭐</span>' : "";
        const hasRunningChild = g.threads.some((t) => state.activeThreadIds.has(t.id));
        const unreadChildCount = g.threads.filter((t) => !state.activeThreadIds.has(t.id) && state.unreadThreadIds.has(t.id)).length;
        const folderStatusDot = collapsed
          ? hasRunningChild
            ? '<span class="streaming-pulse" title="Bu klasörde yanıt hazırlanıyor"></span> '
            : unreadChildCount > 0
            ? `<span class="unread-dot" title="Bu klasörde ${unreadChildCount} okunmamış yanıt var"></span> `
            : ""
          : "";
        const childrenHtml = collapsed
          ? ""
          : g.threads.length
          ? `<div class="proj-folder-children">${g.threads.map((t) => renderChatRowHtml(t)).join("")}</div>`
          : `<div class="proj-folder-children"><div style="font-size:11.5px;color:var(--text-muted);padding:3px 8px;">Sohbet yok (＋ ile başlatın)</div></div>`;

        html += `
          <div class="project-group">
            <div class="proj-folder-row" data-proj-toggle="${escapeHtml(key)}">
              <div class="proj-folder-title">${folderStatusDot}${folderIcon} <span>${escapeHtml(g.name)}</span>${instrBadge}</div>
              <div class="proj-folder-actions">
                <button
                  class="row-icon-btn"
                  data-edit-proj-name="${escapeHtml(g.name)}"
                  data-edit-proj-id="${escapeHtml(g.id || "")}"
                  title="Proje Ayarları & Kalıcı Talimatlar"
                >📝</button>
                <button
                  class="row-icon-btn"
                  data-new-proj-name="${escapeHtml(g.name)}"
                  data-new-proj-path="${escapeHtml(g.path || "")}"
                  title="${escapeHtml(g.name)} içinde yeni sohbet başlat"
                >＋</button>
              </div>
            </div>
            ${childrenHtml}
          </div>
        `;
      }
    }
  }

  html += `<div class="sidebar-section-head" style="cursor:default;margin-top:10px;"><span>Yakın zamanlılar</span></div>`;
  if (!recentThreads.length) {
    html += `<div style="padding:6px 10px;font-size:12px;color:var(--text-muted);">Henüz genel sohbet yok.</div>`;
  } else {
    const searchVal = (document.getElementById("searchInput")?.value || "").trim();
    const visibleRecent = searchVal
      ? recentThreads
      : recentThreads.slice(0, state.sidebarVisibleRecent || 40);
    html += visibleRecent.map((t) => renderChatRowHtml(t)).join("");
    if (!searchVal && recentThreads.length > visibleRecent.length) {
      html += `<div class="sidebar-more-hint" style="padding:6px 10px;font-size:11px;color:var(--text-muted);text-align:center;">Aşağı kaydırın (${visibleRecent.length}/${recentThreads.length})</div>`;
    }
  }

  listEl.innerHTML = html;
}

export function renderTopbar() {
  const titleEl = document.getElementById("activeThreadTitle");
  const modeBadge = document.getElementById("modeStatusBadge");
  const folderBtn = document.getElementById("btnPickFolder");
  const diffBtn = document.getElementById("btnToggleDiff");

  const isAgent = state.selectedMode === "agent";
  const projPrefix = state.selectedProjectName ? `[${state.selectedProjectName}] ` : "";
  titleEl.textContent = state.activeThread
    ? `${projPrefix}${state.activeThread.title}`
    : isAgent
    ? `${projPrefix}Yeni Proje Agent Oturumu`
    : "Yeni Sohbet";

  if (isAgent) {
    modeBadge.textContent = "⚡ Agent";
    modeBadge.title = "Agent Modu aktif (dosya, kod, terminal, mail). Sohbet Modu'na geçmek için tıklayın.";
    modeBadge.style.background = "rgba(16, 185, 129, 0.16)";
    modeBadge.style.borderColor = "rgba(52, 211, 153, 0.5)";
    modeBadge.style.color = "#6ee7b7";

    folderBtn.classList.remove("hidden");
    diffBtn.classList.toggle("hidden", !state.selectedProjectPath);
    if (state.selectedProjectPath) {
      const parts = state.selectedProjectPath.replace(/\\/g, "/").split("/").filter(Boolean);
      const shortFolder = parts.slice(-2).join("/");
      folderBtn.textContent = `📁 ${shortFolder}`;
      folderBtn.title = state.selectedProjectPath;
      folderBtn.classList.remove("empty");
    } else {
      folderBtn.textContent = "📁 Klasör Bağla";
      folderBtn.classList.add("empty");
    }
  } else {
    modeBadge.textContent = "💬 Sohbet";
    modeBadge.title = "Sohbet Modu aktif. Agent Modu'na geçmek için tıklayın.";
    modeBadge.style.background = "rgba(59, 130, 246, 0.14)";
    modeBadge.style.borderColor = "rgba(96, 165, 250, 0.45)";
    modeBadge.style.color = "#bfdbfe";

    folderBtn.classList.add("hidden");
    diffBtn.classList.add("hidden");
  }
}

export function updateSidebarTabUi() {
  // Unified ChatGPT-style sidebar (no tabs)
}
