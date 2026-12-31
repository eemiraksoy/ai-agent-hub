import { apiFetch, syncModelAndEffortForProvider } from "./api.js";
import { generateAutopilotPlanFromComposer } from "./autopilot.js";
import { enqueueMessageForThread } from "./chat_tools.js";
import { clearReferencedThreads, hideMentionMenu } from "./memory.js";
import {
  renderComposerState,
  renderMessages,
  updateContextTokenCounter,
  updateRunningUi,
} from "./messages.js";
import { closeDiffDrawer, openProjectModal } from "./modals.js";
import { loadScheduledTasks, renderActiveFeatureChips, renderFeatureBars } from "./multi_schedule.js";
import { ensureNotificationPermission } from "./notifications.js";
import {
  clearThreadDraft,
  getCurrentDraftKey,
  getThreadAttachmentsRef,
  invalidatePendingThreadSelect,
  renderQuotas,
  renderSidebarList,
  renderTopbar,
  restoreThreadDraft,
  saveCurrentThreadDraft,
  setThreadAttachments,
  upsertThreadInList,
} from "./sidebar.js";
import { escapeHtml, formatBytes, state } from "./state.js";

// ------------------------------------------------------------------
// Flows: Start New Chat vs Start New Project (Agent)
// ------------------------------------------------------------------
export function startNewChatFlow() {
  invalidatePendingThreadSelect();
  saveCurrentThreadDraft();
  state.activeThread = null;
  state.messages = [];
  state.autopilotPlan = null;
  state.selectedMode = "chat";
  state.selectedProjectName = null;
  state.selectedProjectPath = null;
  closeDiffDrawer();
  clearReferencedThreads();
  document.getElementById("composerWrap").classList.remove("hidden");
  restoreThreadDraft("__new__");
  renderSidebarList();
  renderTopbar();
  renderComposerState();
  renderMessages();
  updateRunningUi();
  updateContextTokenCounter();
  document.getElementById("promptInput").focus();
}

export function startNewProjectFlow() {
  openProjectModal(null);
}

export async function ensureActiveThread() {
  if (state.activeThread) return state.activeThread;
  const data = await apiFetch("/api/threads", {
    method: "POST",
    body: {
      title: "Yeni Sohbet",
      mode: state.selectedMode,
      project_path: state.selectedProjectPath,
      project_name: state.selectedProjectName,
      active_provider: state.selectedProvider,
      active_model: state.selectedModel,
      reasoning_effort: state.selectedEffort,
      handoff_strategy: state.selectedStrategy,
    },
  });
  state.activeThread = data.thread;
  for (const j of [state.voiceJob, ...(state.voiceFailed || [])]) {
    if (j && j.threadKey === "__new__") {
      j.threadKey = data.thread.id;
      j.threadId = data.thread.id;
    }
  }
  upsertThreadInList(data.thread);
  renderSidebarList();
  renderTopbar();
  return data.thread;
}

export function renderPluginToolbar() {
  document.querySelectorAll(".plugin-pill").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.plugin === state.activePlugin);
  });
  const hint = document.getElementById("pluginStatusHint");
  if (!hint) return;
  if (state.activePlugin === "markitdown") {
    hint.textContent = "Hızlı .md";
  } else if (state.activePlugin === "docling") {
    hint.textContent = "Akademik .md";
  } else {
    hint.textContent = "";
  }
  renderActiveFeatureChips();
}

export function renderPendingAttachments() {
  const strip = document.getElementById("attachmentStrip");
  if (!strip) return;
  if (!state.pendingAttachments.length) {
    strip.classList.add("hidden");
    strip.innerHTML = "";
    return;
  }
  strip.classList.remove("hidden");
  strip.innerHTML = state.pendingAttachments
    .map((a) => {
      if (a._converting) {
        return `<div class="att-chip converting">⏳ <span>${escapeHtml(a.name)}</span> <span style="color:#93c5fd;font-size:11px;">${escapeHtml(a._converting)} dönüştürüyor...</span></div>`;
      }
      if (a.converted && a.md_name) {
        const tok = a.estimated_tokens ? `~${a.estimated_tokens} tok` : "";
        return `
          <div class="att-chip converted" title="Orijinal: ${escapeHtml(a.name)} (${formatBytes(a.size_bytes)}) → Markdown: ${formatBytes(a.md_size_bytes)}">
            <span>⚡</span>
            <span><b>${escapeHtml(a.md_name)}</b></span>
            <span class="att-badge">${escapeHtml(a.converter)} ✓ ${tok}</span>
            <button class="att-action-btn preview-md-btn" data-uid="${escapeHtml(a.id)}" title="Markdown İçeriğini Gör">👁</button>
            <button class="att-action-btn remove-att-btn" data-uid="${escapeHtml(a.id)}" title="Kaldır">✕</button>
          </div>
        `;
      }
      const thumb =
        a.kind === "image"
          ? `<img class="att-thumb" src="/api/uploads/${escapeHtml(a.id)}/file" alt="" />`
          : `<span>📄</span>`;
      const errNote = a.error
        ? `<span style="color:#fca5a5;font-size:10.5px;" title="${escapeHtml(a.error)}">⚠</span>`
        : "";
      return `
        <div class="att-chip">
          ${thumb}
          <span>${escapeHtml(a.name)}</span>
          <span style="color:var(--text-muted);font-size:10.5px;">(${formatBytes(a.size_bytes)})</span>
          ${errNote}
          <button class="att-action-btn remove-att-btn" data-uid="${escapeHtml(a.id)}" title="Kaldır">✕</button>
        </div>
      `;
    })
    .join("");
}

export async function uploadSelectedFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;

  const ownerKey = getCurrentDraftKey();
  const activePluginAtStart = state.activePlugin;

async function _compressImageForUpload(file) {
  // Shrink huge mobile camera photos (4-12 MB -> ~180-350 KB, max 1920px JPEG 0.84) for 20x faster 4G upload!
  const mime = (file.type || "").toLowerCase();
  if (!mime.startsWith("image/") || mime === "image/gif" || mime === "image/svg+xml") {
    return { blob: file, name: file.name };
  }
  if (file.size <= 450 * 1024) {
    return { blob: file, name: file.name };
  }
  try {
    let imgSource = null;
    let width = 0;
    let height = 0;
    if (typeof createImageBitmap === "function") {
      try {
        imgSource = await createImageBitmap(file, { imageOrientation: "from-image" });
        width = imgSource.width;
        height = imgSource.height;
      } catch {
        imgSource = null;
      }
    }
    if (!imgSource) {
      const url = URL.createObjectURL(file);
      try {
        imgSource = await new Promise((resolve, reject) => {
          const im = new Image();
          im.onload = () => resolve(im);
          im.onerror = reject;
          im.src = url;
        });
        width = imgSource.naturalWidth || imgSource.width;
        height = imgSource.naturalHeight || imgSource.height;
      } finally {
        URL.revokeObjectURL(url);
      }
    }
    if (!width || !height) return { blob: file, name: file.name };

    const MAX_DIM = 1920;
    const scale = Math.min(1, MAX_DIM / Math.max(width, height));
    const dstW = Math.max(1, Math.round(width * scale));
    const dstH = Math.max(1, Math.round(height * scale));
    const canvas = document.createElement("canvas");
    canvas.width = dstW;
    canvas.height = dstH;
    const ctx = canvas.getContext("2d");
    if (!ctx) return { blob: file, name: file.name };
    ctx.drawImage(imgSource, 0, 0, dstW, dstH);
    if (typeof imgSource.close === "function") {
      try {
        imgSource.close();
      } catch {}
    }

    const compressed = await new Promise((resolve) =>
      canvas.toBlob((b) => resolve(b), "image/jpeg", 0.84)
    );
    if (!compressed || compressed.size >= file.size * 0.92) {
      return { blob: file, name: file.name };
    }
    const baseName = file.name.replace(/\.[^.]+$/, "");
    return { blob: compressed, name: `${baseName}.jpg` };
  } catch {
    return { blob: file, name: file.name };
  }
}

function _uploadFormDataWithProgress(url, formData, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url, true);
    xhr.setRequestHeader("X-Relay-Client", "1");
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && ev.total > 0 && typeof onProgress === "function") {
        onProgress(Math.min(100, Math.round((ev.loaded / ev.total) * 100)));
      }
    };
    xhr.onload = () => {
      let data = {};
      try {
        data = JSON.parse(xhr.responseText || "{}");
      } catch {}
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data);
      } else {
        reject(new Error(data.error || `Dosya yüklenemedi (HTTP ${xhr.status})`));
      }
    };
    xhr.onerror = () => reject(new Error("Ağ bağlantısı kesildi"));
    xhr.ontimeout = () => reject(new Error("Yükleme zaman aşımına uğradı"));
    xhr.send(formData);
  });
}

  // Show temporary uploading placeholders for all files immediately
  const currentList = [...getThreadAttachmentsRef(ownerKey)];
  const entries = files.map((f, idx) => {
    const tid = `tmp-${Date.now()}-${idx}`;
    currentList.push({
      id: tid,
      name: f.name,
      _converting: "Hazırlanıyor",
    });
    return { file: f, tempId: tid };
  });
  setThreadAttachments(ownerKey, currentList);

  const _updateChipStage = (tempId, label) => {
    const list = [...getThreadAttachmentsRef(ownerKey)];
    const idx = list.findIndex((x) => x.id === tempId);
    if (idx >= 0) {
      list[idx] = { ...list[idx], _converting: label };
      setThreadAttachments(ownerKey, list);
    }
  };

  // Upload up to 3 files concurrently with on-device image compression + live % progress
  const _uploadOne = async ({ file, tempId }) => {
    try {
      const prepared = await _compressImageForUpload(file);
      const fd = new FormData();
      fd.append("converter", activePluginAtStart);
      fd.append("file", prepared.blob, prepared.name);
      let lastPct = -1;
      const data = await _uploadFormDataWithProgress(
        `/api/uploads?converter=${encodeURIComponent(activePluginAtStart)}`,
        fd,
        (pct) => {
          if (pct >= 100) {
            _updateChipStage(
              tempId,
              activePluginAtStart === "raw" ? "Kaydediliyor" : activePluginAtStart
            );
          } else if (pct - lastPct >= 10 || lastPct < 0) {
            lastPct = pct;
            _updateChipStage(tempId, `%${pct}`);
          }
        }
      );

      const list = [...getThreadAttachmentsRef(ownerKey)];
      const idx = list.findIndex((x) => x.id === tempId);
      const uploaded = (data.attachments || [])[0];
      if (uploaded) {
        if (idx >= 0) list[idx] = uploaded;
        else list.push(uploaded);
      } else if (idx >= 0) {
        list.splice(idx, 1);
      }
      setThreadAttachments(ownerKey, list);
    } catch (err) {
      const cleaned = getThreadAttachmentsRef(ownerKey).filter((x) => x.id !== tempId);
      setThreadAttachments(ownerKey, cleaned);
      alert(`Dosya yükleme hatası (${file.name}): ${err.message}`);
    }
  };

  const queue = [...entries];
  const workers = Array.from({ length: Math.min(3, queue.length) }, async () => {
    while (queue.length) {
      const next = queue.shift();
      if (next) await _uploadOne(next);
    }
  });
  await Promise.all(workers);
}

export async function applyPluginToPendingAttachments(pluginEngine) {
  state.activePlugin = pluginEngine;
  renderPluginToolbar();

  const ownerKey = getCurrentDraftKey();
  const targets = getThreadAttachmentsRef(ownerKey).filter((a) => !a._converting && a.convertible);
  if (!targets.length) return;

  for (const item of targets) {
    if (pluginEngine === "raw" && !item.converted) continue;
    if (item.converted && item.converter === pluginEngine) continue;
    item._converting = pluginEngine === "raw" ? "Ham" : pluginEngine;
  }
  if (getCurrentDraftKey() === ownerKey) renderPendingAttachments();

  for (const item of targets) {
    try {
      const data = await apiFetch(`/api/uploads/${item.id}/convert`, {
        method: "POST",
        body: { engine: pluginEngine },
      });
      const list = [...getThreadAttachmentsRef(ownerKey)];
      const idx = list.findIndex((x) => x.id === item.id);
      if (idx >= 0) list[idx] = data.attachment;
      setThreadAttachments(ownerKey, list);
    } catch (err) {
      item._converting = null;
      item.error = err.message;
      if (getCurrentDraftKey() === ownerKey) renderPendingAttachments();
    }
  }
}

export async function openMarkdownPreview(uploadId) {
  try {
    const data = await apiFetch(`/api/uploads/${uploadId}/markdown`);
    document.getElementById("mdPreviewBody").textContent = data.markdown || "";
    document.getElementById("mdPreviewModal").classList.remove("hidden");
  } catch (err) {
    alert(`Önizleme açılamadı: ${err.message}`);
  }
}

let _compactModalProvider = "codex";

export function populateCompactModalModels(prov) {
  const row = document.getElementById("compactModelRow");
  const sel = document.getElementById("compactModelSelect");
  if (!row || !sel) return;
  if (prov === "local") {
    row.classList.add("hidden");
    sel.innerHTML = "";
    return;
  }
  row.classList.remove("hidden");
  const cat = state.catalogs?.[prov] || { models: [], default_model: "" };
  const models = cat.models || [];
  const preferred =
    prov === state.selectedProvider && state.selectedModel
      ? state.selectedModel
      : prov === "gemini"
      ? (models.find((m) => String(m.id).includes("hydrogen"))?.id || cat.default_model)
      : cat.default_model || models[0]?.id || "";
  sel.innerHTML = models
    .map((m) => `<option value="${escapeHtml(m.id)}">${escapeHtml(m.label || m.id)}</option>`)
    .join("");
  if (preferred && models.some((m) => m.id === preferred)) {
    sel.value = preferred;
  }
}

export function setCompactModalProvider(prov) {
  _compactModalProvider = prov || state.selectedProvider || "codex";
  document.querySelectorAll("#compactProviderGroup .compact-prov-btn").forEach((b) => {
    const active = b.dataset.compactProv === _compactModalProvider;
    b.classList.toggle("btn-primary", active);
  });
  populateCompactModalModels(_compactModalProvider);
}

export function openCompactModal(prefillFocus = "") {
  if (!state.activeThread || !state.messages.length) {
    alert("Sıkıştırılacak bir sohbet mesajı bulunmuyor.");
    return;
  }
  const modal = document.getElementById("compactModal");
  const focusInp = document.getElementById("compactFocusInput");
  if (!modal) {
    runCompact(prefillFocus, true);
    return;
  }
  const defaultProv = state.selectedProvider || state.activeThread?.active_provider || "codex";
  setCompactModalProvider(defaultProv);
  if (focusInp) focusInp.value = prefillFocus || "";
  modal.classList.remove("hidden");
  if (focusInp) focusInp.focus();
}

export function closeCompactModal() {
  const modal = document.getElementById("compactModal");
  if (modal) modal.classList.add("hidden");
}

export async function runCompact(
  focusNote = "",
  useAi = true,
  providerOverride = null,
  modelOverride = null
) {
  if (!state.activeThread || !state.messages.length) {
    alert("Sıkıştırılacak bir sohbet mesajı bulunmuyor.");
    return;
  }
  const chosenProv = providerOverride || state.selectedProvider || "gemini";
  const btn = document.getElementById("btnCompactThread");
  const qBtn = document.getElementById("btnQuickCompact");
  const prevText = btn ? btn.textContent : "";
  const prevQText = qBtn ? qBtn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "🗜️ Sıkıştırılıyor...";
  }
  if (qBtn) {
    qBtn.disabled = true;
    qBtn.textContent = "🗜️ Sıkıştırılıyor...";
  }
  try {
    const data = await apiFetch(`/api/threads/${state.activeThread.id}/compact`, {
      method: "POST",
      body: {
        use_ai: useAi,
        provider: chosenProv,
        model: modelOverride || null,
        focus_note: focusNote || null,
      },
    });
    if (data.thread) {
      state.activeThread = data.thread;
      upsertThreadInList(data.thread);
    }
    if (data.system_message && !state.messages.find((m) => m.id === data.system_message.id)) {
      state.messages.push(data.system_message);
    }
    renderMessages(true);
    renderTopbar();
    renderSidebarList();
  } catch (err) {
    alert(`/compact hatası: ${err.message}`);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevText || "🗜️ /compact";
    }
    if (qBtn) {
      qBtn.disabled = false;
      qBtn.textContent = prevQText || "🗜️ /compact";
    }
  }
}

export function getCompactModalSelection() {
  const sel = document.getElementById("compactModelSelect");
  const focusInp = document.getElementById("compactFocusInput");
  return {
    provider: _compactModalProvider,
    useAi: _compactModalProvider !== "local",
    model: _compactModalProvider === "local" ? null : (sel?.value || null),
    focusNote: (focusInp?.value || "").trim(),
  };
}

export async function sendMessage(overrideText = null, overrideProvider = null, opts = null) {
  const hasOverride = typeof overrideText === "string";
  const input = document.getElementById("promptInput");
  let text = hasOverride ? overrideText.trim() : input.value.trim();
  const readyAtts = hasOverride
    ? Array.isArray(opts?.attachments)
      ? opts.attachments
      : []
    : state.pendingAttachments.filter((a) => !a._converting);
  if (!text && !readyAtts.length) return;
  ensureNotificationPermission();

  // Hide slash & mention menus if open
  const slashMenu = document.getElementById("slashMenu");
  if (slashMenu) slashMenu.classList.add("hidden");
  hideMentionMenu();
  const refThreadIds = hasOverride
    ? Array.isArray(opts?.referenced_thread_ids)
      ? opts.referenced_thread_ids
      : []
    : (state.referencedThreads || []).map((t) => t.id);

  // Slash command: /compact [gpt|claude|gemini|local] [optional focus note]
  if (/^\/compact(\s|$)/i.test(text) && !readyAtts.length) {
    const arg = text.replace(/^\/compact\s*/i, "").trim();
    if (!hasOverride) {
      input.value = "";
      input.style.height = "auto";
    }
    if (!arg) {
      openCompactModal("");
      return;
    }
    const parts = arg.split(/\s+/);
    const first = parts[0].toLowerCase();
    const provAliases = { gpt: "codex", chatgpt: "codex", codex: "codex", claude: "claude", gemini: "gemini" };
    if (first === "local" || first === "yerel") {
      await runCompact(parts.slice(1).join(" "), false);
    } else if (provAliases[first]) {
      await runCompact(parts.slice(1).join(" "), true, provAliases[first], null);
    } else {
      await runCompact(arg, true, state.selectedProvider || "gemini", state.selectedModel || null);
    }
    return;
  }

  // Personal /slash prompt templates expansion
  if (text.startsWith("/") && state.templates.length) {
    const firstWord = text.split(/\s+/)[0].toLowerCase();
    const matched = state.templates.find((t) => t.cmd.toLowerCase() === firstWord);
    if (matched) {
      const rest = text.slice(firstWord.length).trim();
      text = rest ? `${matched.prompt}\n\n${rest}` : matched.prompt;
    }
  }

  if (state.pendingAttachments.some((a) => a._converting) && !hasOverride) {
    alert("Dosya dönüştürme işlemi henüz devam ediyor, lütfen 1-2 saniye bekleyin.");
    return;
  }

  // Message Queue: if AI is currently running on this thread, queue message cleanly instead of failing!
  const isCurrentThreadRunning = Boolean(
    state.activeThread && state.activeThreadIds.has(state.activeThread.id)
  );
  if (isCurrentThreadRunning && !state.scheduleMode) {
    const draftKeyBeforeQueue = getCurrentDraftKey();
    enqueueMessageForThread(state.activeThread.id, {
      text,
      provider: overrideProvider || state.selectedProvider,
      model: opts?.model ?? state.selectedModel,
      effort: opts?.effort ?? state.selectedEffort,
      mode: opts?.mode || state.selectedMode,
      project_path: state.selectedProjectPath,
      handoff_strategy: state.selectedStrategy,
      attachments: readyAtts,
      approval_policy: state.approvalPolicy || "auto",
      referenced_thread_ids: refThreadIds,
    });
    if (!hasOverride) {
      input.value = "";
      input.style.height = "auto";
      state.pendingAttachments = [];
      clearReferencedThreads();
      clearThreadDraft(draftKeyBeforeQueue);
      renderPendingAttachments();
    }
    return;
  }

  // Schedule Mode: save message/agent task to fire automatically at chosen time OR when PC comes online
  if (state.scheduleMode && !hasOverride) {
    const trigType = state.scheduleTriggerType === "on_pc_online" ? "on_pc_online" : "time";
    const dtInput = document.getElementById("scheduleDateTimeInput");
    const rawDt = dtInput ? dtInput.value : "";
    const targetMs = trigType === "on_pc_online" ? Date.now() : (rawDt ? new Date(rawDt).getTime() : 0);
    if (trigType === "time" && (!targetMs || Number.isNaN(targetMs) || targetMs <= Date.now() + 5000)) {
      alert("Lütfen şu andan ileri bir tarih ve saat seçin (veya 'PC Açılınca' seçeneğini kullanın).");
      return;
    }
    const attIds = readyAtts.map((a) => a.id);
    const draftKeyBeforeSend = getCurrentDraftKey();
    input.value = "";
    input.style.height = "auto";
    state.pendingAttachments = [];
    clearThreadDraft(draftKeyBeforeSend);
    renderPendingAttachments();
    try {
      const thread = await ensureActiveThread();
      const useMulti = state.multiSendMode && state.multiSendProviders.length >= 2;
      const multiModels = {};
      const multiEfforts = {};
      if (useMulti) {
        for (const p of state.multiSendProviders) {
          const pref = state.providerPrefs[p] || {};
          const cat = state.catalogs[p] || {};
          multiModels[p] = pref.model || cat.default_model || null;
          multiEfforts[p] = pref.effort || cat.default_effort || null;
        }
      }
      await apiFetch(`/api/threads/${thread.id}/schedules`, {
        method: "POST",
        body: {
          content: text,
          provider: state.selectedProvider,
          model: state.selectedModel,
          reasoning_effort: state.selectedEffort,
          mode: state.selectedMode,
          project_path: state.selectedProjectPath,
          handoff_strategy: state.selectedStrategy,
          attachment_ids: attIds,
          approval_policy: state.approvalPolicy || "auto",
          scheduled_for: targetMs,
          trigger_type: trigType,
          multi_providers: useMulti ? state.multiSendProviders : [],
          multi_models: multiModels,
          multi_efforts: multiEfforts,
        },
      });
      state.scheduleMode = false;
      state.scheduleTriggerType = "time";
      document.getElementById("btnSchedOnPcOnline")?.classList.remove("active");
      renderFeatureBars();
      await loadScheduledTasks(thread.id);
    } catch (err) {
      alert(`Zamanlama hatası: ${err.message}`);
      input.value = text;
      state.pendingAttachments = readyAtts;
      renderPendingAttachments();
    }
    return;
  }

  // Multi-Send Mode: send same message to 2-3 selected AIs in parallel!
  if (state.multiSendMode && !hasOverride && state.multiSendProviders.length >= 2) {
    const attIds = readyAtts.map((a) => a.id);
    const draftKeyBeforeSend = getCurrentDraftKey();
    input.value = "";
    input.style.height = "auto";
    state.pendingAttachments = [];
    clearThreadDraft(draftKeyBeforeSend);
    renderPendingAttachments();

    // Optimistic UI for Multi-Send too
    const optMultiBase = `optm-${Date.now()}`;
    state.messages.push({
      id: `${optMultiBase}-u`,
      role: "user",
      content: text || "Ekli dosyaları incele ve değerlendir.",
      attachments: readyAtts,
      created_at: Date.now(),
      _optimistic: true,
    });
    for (const p of state.multiSendProviders) {
      state.messages.push({
        id: `${optMultiBase}-${p}`,
        role: "assistant",
        content: "",
        provider: p,
        created_at: Date.now(),
        _optimistic: true,
      });
    }
    const prevMultiTid = state.activeThread?.id || "__optimistic__";
    state.activeThreadIds.add(prevMultiTid);
    renderMessages(true);
    updateRunningUi();

    try {
      const thread = await ensureActiveThread();
      state.activeThreadIds.delete("__optimistic__");
      state.activeThreadIds.add(thread.id);
      const modelsMap = {};
      const effortsMap = {};
      for (const p of state.multiSendProviders) {
        const pref = state.providerPrefs[p] || {};
        const cat = state.catalogs[p] || {};
        modelsMap[p] = pref.model || cat.default_model || null;
        effortsMap[p] = pref.effort || cat.default_effort || null;
      }
      await apiFetch(`/api/threads/${thread.id}/messages/multi`, {
        method: "POST",
        body: {
          content: text,
          providers: state.multiSendProviders,
          models: modelsMap,
          efforts: effortsMap,
          mode: state.selectedMode,
          project_path: state.selectedProjectPath,
          handoff_strategy: state.selectedStrategy,
          attachment_ids: attIds,
          approval_policy: state.approvalPolicy || "auto",
          referenced_thread_ids: refThreadIds,
        },
      });
      clearReferencedThreads();
    } catch (err) {
      state.messages = state.messages.filter((m) => !m._optimistic);
      state.activeThreadIds.delete(prevMultiTid);
      state.activeThreadIds.delete("__optimistic__");
      renderMessages(false);
      updateRunningUi();
      alert(`Çoklu gönderim hatası: ${err.message}`);
      input.value = text;
      state.pendingAttachments = readyAtts;
      renderPendingAttachments();
    }
    return;
  }

  // Autopilot Mode: generate 3-5 phase plan first (never executes until user approves!)
  if (state.autopilotMode && !hasOverride) {
    const draftKeyBeforePlan = getCurrentDraftKey();
    input.value = "";
    input.style.height = "auto";
    state.pendingAttachments = [];
    clearThreadDraft(draftKeyBeforePlan);
    renderPendingAttachments();
    const ok = await generateAutopilotPlanFromComposer(text, readyAtts);
    if (!ok) {
      input.value = text;
      state.pendingAttachments = readyAtts;
      renderPendingAttachments();
    }
    return;
  }

  const targetProv = overrideProvider || state.selectedProvider;
  if (overrideProvider && overrideProvider !== state.selectedProvider) {
    state.selectedProvider = overrideProvider;
    syncModelAndEffortForProvider(overrideProvider);
    renderComposerState();
    renderQuotas();
  }

  const attIds = readyAtts.map((a) => a.id);
  const draftKeyBeforeSend = getCurrentDraftKey();
  if (!hasOverride) {
    input.value = "";
    input.style.height = "auto";
    state.pendingAttachments = [];
    clearReferencedThreads();
    clearThreadDraft(draftKeyBeforeSend);
    renderPendingAttachments();
  }

  // Optimistic UI: render user message + AI thinking bubble IMMEDIATELY (0ms latency)
  // so the prompt never "disappears into thin air" while the request starts!
  const optIdBase = `opt-${Date.now()}`;
  const optUserMsg = {
    id: `${optIdBase}-u`,
    role: "user",
    content: text || "Ekli dosyaları incele ve değerlendir.",
    attachments: readyAtts,
    created_at: Date.now(),
    _optimistic: true,
  };
  const optAsstMsg = {
    id: `${optIdBase}-a`,
    role: "assistant",
    content: "",
    provider: targetProv,
    model: state.selectedModel,
    reasoning_effort: state.selectedEffort,
    created_at: Date.now(),
    _optimistic: true,
  };
  state.messages.push(optUserMsg, optAsstMsg);
  const prevActiveTid = state.activeThread?.id || "__optimistic__";
  state.activeThreadIds.add(prevActiveTid);
  renderMessages(true);
  updateRunningUi();

  try {
    const thread = await ensureActiveThread();
    state.activeThreadIds.delete("__optimistic__");
    state.activeThreadIds.add(thread.id);
    const resp = await apiFetch(`/api/threads/${thread.id}/messages`, {
      method: "POST",
      body: {
        content: text,
        provider: targetProv,
        model: state.selectedModel,
        reasoning_effort: state.selectedEffort,
        mode: state.selectedMode,
        project_path: state.selectedProjectPath,
        handoff_strategy: state.selectedStrategy,
        attachment_ids: attIds,
        approval_policy: state.approvalPolicy || "auto",
        referenced_thread_ids: refThreadIds,
      },
    });
    // Also reconcile from HTTP response in case WebSocket turn_started was delayed/missed
    if (resp && resp.user_message && resp.assistant_message && state.activeThread?.id === thread.id) {
      state.messages = state.messages.filter((m) => !m._optimistic);
      if (!state.messages.find((m) => m.id === resp.user_message.id)) {
        state.messages.push(resp.user_message);
      }
      if (!state.messages.find((m) => m.id === resp.assistant_message.id)) {
        state.messages.push(resp.assistant_message);
      }
      renderMessages(true);
      updateRunningUi();
    }
  } catch (err) {
    state.messages = state.messages.filter((m) => !m._optimistic);
    state.activeThreadIds.delete(prevActiveTid);
    state.activeThreadIds.delete("__optimistic__");
    renderMessages(false);
    updateRunningUi();
    alert(`Mesaj gönderilemedi: ${err.message}`);
    if (!hasOverride) {
      input.value = text;
      state.pendingAttachments = readyAtts;
      renderPendingAttachments();
    } else {
      throw err;
    }
  }
}
