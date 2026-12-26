import { apiFetch } from "./api.js";
import { escapeHtml, getProviderMeta, state } from "./state.js";

// ------------------------------------------------------------------
// 1. @Sohbet Reference Autocomplete & Chips
// ------------------------------------------------------------------
let _mentionActiveIdx = 0;
let _mentionCandidates = [];

export function addReferencedThread(thread) {
  if (!thread || !thread.id) return;
  if (state.activeThread && state.activeThread.id === thread.id) return;
  if (!state.referencedThreads.some((x) => x.id === thread.id)) {
    state.referencedThreads.push({
      id: thread.id,
      title: thread.title || "Sohbet",
      project_name: thread.project_name || null,
    });
  }
  renderReferencedThreadsStrip();
}

export function removeReferencedThread(threadId) {
  state.referencedThreads = (state.referencedThreads || []).filter((x) => x.id !== threadId);
  renderReferencedThreadsStrip();
}

export function clearReferencedThreads() {
  state.referencedThreads = [];
  renderReferencedThreadsStrip();
}

export function renderReferencedThreadsStrip() {
  const host = document.getElementById("referencedThreadsStrip");
  if (!host) return;
  const list = state.referencedThreads || [];
  if (!list.length) {
    host.classList.add("hidden");
    host.innerHTML = "";
    return;
  }
  host.classList.remove("hidden");
  host.innerHTML = list
    .map((t) => {
      const proj = t.project_name ? ` <span class="ref-chip-proj">${escapeHtml(t.project_name)}</span>` : "";
      return `
        <span class="ref-thread-chip" data-ref-tid="${escapeHtml(t.id)}" title="Bu geçmiş sohbet sorunun bağlamına eklenecek">
          <span>@${escapeHtml(t.title)}</span>${proj}
          <button type="button" class="ref-chip-del" data-remove-ref="${escapeHtml(t.id)}" title="Referansı kaldır">✕</button>
        </span>
      `;
    })
    .join("");
}

function _getMentionTokenAtCursor(inputEl) {
  if (!inputEl) return null;
  const val = inputEl.value || "";
  const pos = typeof inputEl.selectionStart === "number" ? inputEl.selectionStart : val.length;
  const before = val.slice(0, pos);
  // Match '@' at start of string or right after whitespace, followed by optional search text (no newline)
  const m = before.match(/(?:^|\s)@([^\n@]{0,50})$/);
  if (!m) return null;
  const query = m[1];
  const tokenStart = pos - query.length - 1; // points to '@'
  return { query, start: tokenStart, end: pos };
}

export function hideMentionMenu() {
  const menu = document.getElementById("mentionMenu");
  if (menu) menu.classList.add("hidden");
  _mentionCandidates = [];
  _mentionActiveIdx = 0;
}

export function renderMentionMenu(inputEl) {
  const menu = document.getElementById("mentionMenu");
  if (!menu || !inputEl) return false;
  const tok = _getMentionTokenAtCursor(inputEl);
  if (!tok) {
    hideMentionMenu();
    return false;
  }

  const q = tok.query.trim().toLowerCase();
  const activeId = state.activeThread?.id || null;
  const alreadyIds = new Set((state.referencedThreads || []).map((x) => x.id));

  const matches = (state.threads || [])
    .filter((t) => {
      if (t.id === activeId || alreadyIds.has(t.id)) return false;
      if (!q) return true;
      const hay = `${t.title || ""} ${t.project_name || ""}`.toLowerCase();
      return hay.includes(q);
    })
    .slice(0, 8);

  _mentionCandidates = matches;
  if (!matches.length) {
    menu.innerHTML = `<div class="mention-empty">Eşleşen geçmiş sohbet bulunamadı</div>`;
    menu.classList.remove("hidden");
    return true;
  }

  _mentionActiveIdx = Math.max(0, Math.min(_mentionActiveIdx, matches.length - 1));
  menu.innerHTML = `
    <div class="mention-menu-head">Geçmiş Sohbet Referans Ekle (@)</div>
    ${matches
      .map((t, idx) => {
        const proj = t.project_name ? `<span class="mention-proj">${escapeHtml(t.project_name)}</span>` : "";
        const provMeta = getProviderMeta(t.active_provider || "gemini", t.mode || "chat");
        return `
          <div class="mention-item ${idx === _mentionActiveIdx ? "active" : ""}" data-mention-idx="${idx}">
            <span class="mention-title">${escapeHtml(t.title || "Sohbet")}</span>
            <span class="mention-meta">${proj}<span class="mention-prov">${provMeta.icon}</span></span>
          </div>
        `;
      })
      .join("")}
  `;
  menu.classList.remove("hidden");
  return true;
}

export function selectMentionCandidate(inputEl, index) {
  const chosen = _mentionCandidates[index];
  if (!chosen || !inputEl) return false;
  const tok = _getMentionTokenAtCursor(inputEl);
  if (tok) {
    const val = inputEl.value;
    const before = val.slice(0, tok.start);
    const after = val.slice(tok.end);
    inputEl.value = (before + after).replace(/\s{2,}/g, " ");
    const newPos = Math.min(tok.start, inputEl.value.length);
    inputEl.setSelectionRange(newPos, newPos);
  }
  addReferencedThread(chosen);
  hideMentionMenu();
  inputEl.focus();
  return true;
}

export function handleMentionKeydown(e, inputEl) {
  const menu = document.getElementById("mentionMenu");
  if (!menu || menu.classList.contains("hidden") || !_mentionCandidates.length) return false;
  if (e.key === "ArrowDown") {
    e.preventDefault();
    _mentionActiveIdx = (_mentionActiveIdx + 1) % _mentionCandidates.length;
    renderMentionMenu(inputEl);
    return true;
  }
  if (e.key === "ArrowUp") {
    e.preventDefault();
    _mentionActiveIdx = (_mentionActiveIdx - 1 + _mentionCandidates.length) % _mentionCandidates.length;
    renderMentionMenu(inputEl);
    return true;
  }
  if (e.key === "Enter" || e.key === "Tab") {
    e.preventDefault();
    selectMentionCandidate(inputEl, _mentionActiveIdx);
    return true;
  }
  if (e.key === "Escape") {
    e.preventDefault();
    hideMentionMenu();
    return true;
  }
  return false;
}

// ------------------------------------------------------------------
// 2. Shared Cross-AI Memory Manager Modal
// ------------------------------------------------------------------
const CAT_LABELS = {
  profile: "Profil",
  preference: "Tercih",
  decision: "Karar",
  fact: "Bilgi",
  rule: "Kural",
};

export async function loadMemories() {
  try {
    const data = await apiFetch("/api/memories");
    state.memories = data.memories || [];
    if (data.settings) {
      state.memorySettings = data.settings;
    }
  } catch (_e) {
    // ignore transient load failure
  }
}

export async function openMemoryModal(prefillText = "", defaultScope = null) {
  await loadMemories();
  const modal = document.getElementById("memoryModal");
  if (!modal) return;

  const chkShared = document.getElementById("chkSharedMemoryEnabled");
  const chkRecall = document.getElementById("chkAutoCrossRecall");
  if (chkShared) chkShared.checked = state.memorySettings?.shared_memory_enabled !== false;
  if (chkRecall) chkRecall.checked = state.memorySettings?.auto_cross_thread_recall !== false;

  const scopeSel = document.getElementById("memScopeSelect");
  const projOpt = document.getElementById("memScopeProjectOpt");
  const activeProj = state.selectedProjectName || state.activeThread?.project_name || "";
  if (projOpt) {
    if (activeProj) {
      projOpt.textContent = `📁 Proje: ${activeProj}`;
      projOpt.disabled = false;
    } else {
      projOpt.textContent = "📁 Bu Proje (önce proje seçin)";
      projOpt.disabled = true;
    }
  }
  if (scopeSel) {
    scopeSel.value = defaultScope === "project" && activeProj ? "project" : "global";
  }

  const inp = document.getElementById("memNewInput");
  if (inp) {
    inp.value = prefillText ? String(prefillText).trim().slice(0, 480) : "";
  }

  renderMemoryModalList();
  modal.classList.remove("hidden");
  if (inp) inp.focus();
}

export function renderMemoryModalList() {
  const listEl = document.getElementById("memoryListContainer");
  const countEl = document.getElementById("memoryCountBadge");
  if (!listEl) return;

  const filter = state.memoryFilterScope || "all";
  const all = state.memories || [];
  if (countEl) countEl.textContent = `${all.length} kayıt`;

  const activeProj = state.selectedProjectName || state.activeThread?.project_name || "";
  const shown = all.filter((m) => {
    if (filter === "global") return m.scope === "global";
    if (filter === "project") {
      return m.scope === "project" && (!activeProj || (m.project_name || "").toLowerCase() === activeProj.toLowerCase());
    }
    return true;
  });

  if (!shown.length) {
    listEl.innerHTML = `
      <div style="padding:18px;text-align:center;color:var(--text-muted);font-size:12.5px;">
        Henüz hafıza kaydı yok. Gemini, Claude veya ChatGPT ile konuştukça kalıcı bilgiler otomatik eklenir; istersen yukarıdan kendin de ekleyebilirsin (veya ChatGPT hafızanı satır satır yapıştırabilirsin).
      </div>
    `;
    return;
  }

  const provLabel = (p) => {
    if (p === "gemini") return "✦ Gemini";
    if (p === "claude") return "◈ Claude";
    if (p === "codex") return "◉ ChatGPT";
    return "👤 Siz";
  };

  listEl.innerHTML = shown
    .map((m) => {
      const scopeTag =
        m.scope === "project" && m.project_name
          ? `<span class="mem-tag proj">📁 ${escapeHtml(m.project_name)}</span>`
          : `<span class="mem-tag global">🌐 Genel</span>`;
      const catTag = `<span class="mem-tag">${escapeHtml(CAT_LABELS[m.category] || m.category)}</span>`;
      const srcTag = `<span class="mem-src">${provLabel(m.source_provider)}${m.auto_extracted ? " • oto" : ""}</span>`;
      return `
        <div class="mem-card" data-mem-id="${escapeHtml(m.id)}">
          <div class="mem-card-top">
            <div class="mem-card-tags">${scopeTag}${catTag}${srcTag}</div>
            <button type="button" class="btn btn-sm" data-del-mem="${escapeHtml(m.id)}" title="Hafızadan sil">🗑</button>
          </div>
          <div class="mem-card-text">${escapeHtml(m.content)}</div>
        </div>
      `;
    })
    .join("");
}

export function bindMemoryEvents() {
  const inputEl = document.getElementById("promptInput");
  const mentionMenu = document.getElementById("mentionMenu");

  if (inputEl) {
    inputEl.addEventListener("input", () => renderMentionMenu(inputEl));
    inputEl.addEventListener("click", () => renderMentionMenu(inputEl));
  }

  if (mentionMenu) {
    mentionMenu.onclick = (e) => {
      const row = e.target.closest("[data-mention-idx]");
      if (row && inputEl) {
        selectMentionCandidate(inputEl, Number(row.getAttribute("data-mention-idx")));
      }
    };
  }

  const refStrip = document.getElementById("referencedThreadsStrip");
  if (refStrip) {
    refStrip.onclick = (e) => {
      const del = e.target.closest("[data-remove-ref]");
      if (del) removeReferencedThread(del.getAttribute("data-remove-ref"));
    };
  }

  // Open Memory Modal buttons (Topbar More menu & Composer '+' menu)
  const openBtns = ["btnOpenMemoryTop", "btnOpenMemoryPlus"];
  for (const id of openBtns) {
    const el = document.getElementById(id);
    if (el) el.onclick = () => openMemoryModal();
  }

  const btnClose = document.getElementById("btnCloseMemoryModal");
  if (btnClose) {
    btnClose.onclick = () => document.getElementById("memoryModal")?.classList.add("hidden");
  }

  // Filter tabs inside Memory Modal
  document.querySelectorAll("[data-mem-filter]").forEach((btn) => {
    btn.onclick = () => {
      state.memoryFilterScope = btn.getAttribute("data-mem-filter") || "all";
      document.querySelectorAll("[data-mem-filter]").forEach((b) => b.classList.toggle("active", b === btn));
      renderMemoryModalList();
    };
  });

  // Settings toggles
  const saveMemSettings = async () => {
    const shared = document.getElementById("chkSharedMemoryEnabled")?.checked !== false;
    const recall = document.getElementById("chkAutoCrossRecall")?.checked !== false;
    state.memorySettings = { shared_memory_enabled: shared, auto_cross_thread_recall: recall };
    try {
      await apiFetch("/api/memories/settings", {
        method: "POST",
        body: state.memorySettings,
      });
    } catch (_e) {}
  };
  document.getElementById("chkSharedMemoryEnabled")?.addEventListener("change", saveMemSettings);
  document.getElementById("chkAutoCrossRecall")?.addEventListener("change", saveMemSettings);

  // Add manual memory (single or multi-line bulk paste!)
  const btnAdd = document.getElementById("btnAddMemoryItem");
  if (btnAdd) {
    btnAdd.onclick = async () => {
      const inp = document.getElementById("memNewInput");
      const raw = (inp?.value || "").trim();
      if (!raw) return;
      const scope = document.getElementById("memScopeSelect")?.value || "global";
      const category = document.getElementById("memCategorySelect")?.value || "fact";
      const activeProj = state.selectedProjectName || state.activeThread?.project_name || null;
      const isBulk = raw.includes("\n");
      btnAdd.disabled = true;
      try {
        await apiFetch("/api/memories", {
          method: "POST",
          body: isBulk
            ? { bulk_text: raw, scope, project_name: scope === "project" ? activeProj : null, category }
            : { content: raw, scope, project_name: scope === "project" ? activeProj : null, category },
        });
        if (inp) inp.value = "";
        await loadMemories();
        renderMemoryModalList();
      } catch (err) {
        alert(err.message || "Hafıza eklenemedi.");
      } finally {
        btnAdd.disabled = false;
      }
    };
  }

  // Delete memory item
  const listEl = document.getElementById("memoryListContainer");
  if (listEl) {
    listEl.onclick = async (e) => {
      const delBtn = e.target.closest("[data-del-mem]");
      if (!delBtn) return;
      const mid = delBtn.getAttribute("data-del-mem");
      await apiFetch(`/api/memories/${mid}`, { method: "DELETE" });
      state.memories = (state.memories || []).filter((x) => x.id !== mid);
      renderMemoryModalList();
    };
  }
}
