import { apiFetch, syncModelAndEffortForProvider } from "./api.js";
import { bindAutopilotEvents, renderAutopilotConfigBar, renderAutopilotPlanCard } from "./autopilot.js";
import {
  buildSynthesisPrompt,
  clearThreadQueue,
  closeChatSearch,
  jumpToMessageById,
  navigateChatSearch,
  openChatSearch,
  removeQueuedMessage,
  runChatSearch,
  scheduleChatSearch,
  syncStarFilterButton,
  toggleMessageFlag,
} from "./chat_tools.js";
import {
  applyPluginToPendingAttachments,
  closeCompactModal,
  ensureActiveThread,
  getCompactModalSelection,
  openCompactModal,
  openMarkdownPreview,
  renderPendingAttachments,
  renderPluginToolbar,
  runCompact,
  sendMessage,
  setCompactModalProvider,
  startNewChatFlow,
  startNewProjectFlow,
  uploadSelectedFiles,
} from "./composer.js";
import {
  loadOlderMessagesOnScroll,
  renderComposerState,
  renderMessages,
  renderOverviewPanel,
  updateContextTokenCounter,
  updateSwitchNotice,
} from "./messages.js";
import { bindChatMinimapEvents, scrollMessageCardIntoView, updateActiveMinimapDot } from "./minimap.js";
import {
  applyAppUpdate,
  applyAppearance,
  checkForAppUpdate,
  closeDiffDrawer,
  exportThreadMarkdown,
  exportThreadPdf,
  loadUpdateStatus,
  navigateFolderBrowser,
  openCmdPalette,
  openFolderModal,
  openHealthModal,
  openMoveProjectModal,
  openProjectModal,
  refreshDiff,
  renderCmdPalette,
  renderSlashMenu,
  renderTemplatesList,
  toggleVoiceInput,
} from "./modals.js";
import {
  bindMemoryEvents,
  handleMentionKeydown,
  hideMentionMenu,
  openMemoryModal,
} from "./memory.js";
import { renderFeatureBars } from "./multi_schedule.js";
import {
  closeTrackedNotification,
  ensureNotificationPermission,
  renderPendingApprovals,
  showReplyNotification,
  updateNotificationStatusUi,
} from "./notifications.js";
import {
  bindPowerFeatureEvents,
  forkThreadFromMessage,
  loadWorktreeStatus,
  openArtifactPreview,
  restoreMessageCheckpoint,
  toggleMultiSplitEnabled,
} from "./power_features.js";
import {
  bindRemoteAndMobileEvents,
  closeMobileSidebar,
  toggleSidebarResponsive,
} from "./remote.js";
import {
  clearThreadDraft,
  invalidatePendingThreadSelect,
  loadQuotas,
  loadThreads,
  renderQuotas,
  renderSidebarList,
  renderTopbar,
  restoreThreadDraft,
  saveCurrentThreadDraft,
  selectThread,
  syncLocalHistory,
  updateSidebarTabUi,
  upsertThreadInList,
} from "./sidebar.js";
import { state } from "./state.js";
import { bindUsageEvents } from "./usage.js";

// ------------------------------------------------------------------
// Event Listeners Initialization
// ------------------------------------------------------------------
export function bindEvents() {
  document.getElementById("btnToggleSidebar").onclick = () => {
    toggleSidebarResponsive();
  };

  document.getElementById("btnNewChat").onclick = () => {
    closeMobileSidebar();
    startNewChatFlow();
  };
  const btnNewAgent = document.getElementById("btnNewAgent");
  if (btnNewAgent) {
    btnNewAgent.onclick = () => {
      invalidatePendingThreadSelect();
      closeMobileSidebar();
      saveCurrentThreadDraft();
      state.activeThread = null;
      state.messages = [];
      state.autopilotPlan = null;
      state.selectedMode = "agent";
      state.selectedProjectPath = null;
      state.selectedProjectName = null;
      restoreThreadDraft("__new__");
      renderSidebarList();
      renderTopbar();
      renderComposerState();
      renderAutopilotPlanCard();
      renderMessages();
      updateContextTokenCounter();
      document.getElementById("promptInput").focus();
    };
  }
  document.getElementById("btnNewProject").onclick = () => startNewProjectFlow();

  // Clickable Topbar Mode Switcher (💬 Sohbet Modu ↔ ⚡ Agent Modu)
  const modeBadgeEl = document.getElementById("modeStatusBadge");
  if (modeBadgeEl) {
    modeBadgeEl.onclick = async () => {
      const nextMode = state.selectedMode === "agent" ? "chat" : "agent";
      state.selectedMode = nextMode;
      if (state.activeThread) {
        try {
          const patched = await apiFetch(`/api/threads/${state.activeThread.id}`, {
            method: "PATCH",
            body: { mode: nextMode },
          });
          state.activeThread = patched.thread;
          upsertThreadInList(patched.thread);
        } catch (_e) {}
      }
      renderTopbar();
      renderComposerState();
      renderSidebarList();
      if (nextMode === "agent" && state.selectedProjectPath) {
        refreshDiff();
      } else {
        closeDiffDrawer();
      }
    };
  }

  document.getElementById("btnSyncLocal").onclick = () => syncLocalHistory(true);

  document.getElementById("btnOpenWebImport").onclick = () => {
    document.getElementById("webImportStatus").textContent = "";
    document.getElementById("webImportModal").classList.remove("hidden");
  };
  document.getElementById("btnCloseWebImport").onclick = () =>
    document.getElementById("webImportModal").classList.add("hidden");
  document.getElementById("btnUploadArchive").onclick = async () => {
    const fileInp = document.getElementById("archiveFileInput");
    const statusEl = document.getElementById("webImportStatus");
    if (!fileInp.files || !fileInp.files.length) {
      statusEl.textContent = "Lütfen bir veya birden fazla .zip / .json dosyası seçin.";
      return;
    }
    const fd = new FormData();
    for (const f of fileInp.files) {
      fd.append("files", f);
    }
    statusEl.textContent = `${fileInp.files.length} dosya ayrıştırılıyor ve projeler gruplanıyor...`;
    try {
      const res = await fetch("/api/import-archive", {
        method: "POST",
        headers: { "X-Relay-Client": "1" },
        body: fd,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Yükleme başarısız");
      const st = data.stats || {};
      const parts = [`✓ ${st.imported || 0} yeni sohbet eklendi`];
      if (st.projects_imported) parts.push(`${st.projects_imported} proje klasörü oluşturuldu`);
      if (st.updated_projects) parts.push(`${st.updated_projects} mevcut sohbet projesine taşındı`);
      if (st.skipped) parts.push(`${st.skipped} zaten mevcuttu`);
      statusEl.textContent = parts.join(" • ") + ".";
      await loadThreads();
      setTimeout(() => {
        document.getElementById("webImportModal").classList.add("hidden");
      }, 1800);
    } catch (err) {
      statusEl.textContent = `Hata: ${err.message}`;
    }
  };

  let _searchDebounceTimer = null;
  document.getElementById("searchInput").oninput = (e) => {
    const val = e.target.value;
    if (_searchDebounceTimer) clearTimeout(_searchDebounceTimer);
    _searchDebounceTimer = setTimeout(() => loadThreads(val), 200);
  };

  document.getElementById("threadList").onclick = async (e) => {
    if (e.target.closest("#btnToggleProjectsSection")) {
      state.projectsSectionCollapsed = !state.projectsSectionCollapsed;
      renderSidebarList();
      return;
    }

    const editProjBtn = e.target.closest("[data-edit-proj-name]");
    if (editProjBtn) {
      e.stopPropagation();
      const pId = editProjBtn.getAttribute("data-edit-proj-id");
      const pName = editProjBtn.getAttribute("data-edit-proj-name");
      let projObj = state.projects.find((p) => (pId && p.id === pId) || p.name.toLowerCase() === pName.toLowerCase());
      if (!projObj) {
        const created = await apiFetch("/api/projects", { method: "POST", body: { name: pName } });
        projObj = created.project;
        await loadThreads();
      }
      openProjectModal(projObj);
      return;
    }

    const addProjChatBtn = e.target.closest("[data-new-proj-name]");
    if (addProjChatBtn) {
      e.stopPropagation();
      invalidatePendingThreadSelect();
      const pName = addProjChatBtn.getAttribute("data-new-proj-name");
      const pPath = addProjChatBtn.getAttribute("data-new-proj-path") || null;
      state.activeThread = null;
      state.messages = [];
      state.selectedProjectName = pName;
      state.selectedProjectPath = pPath;
      state.selectedMode = pPath ? "agent" : "chat";
      renderSidebarList();
      renderTopbar();
      renderComposerState();
      renderMessages();
      updateContextTokenCounter();
      document.getElementById("promptInput").focus();
      return;
    }

    const toggleHeader = e.target.closest("[data-proj-toggle]");
    if (toggleHeader) {
      const key = toggleHeader.getAttribute("data-proj-toggle");
      if (state.expandedProjects.has(key)) state.expandedProjects.delete(key);
      else state.expandedProjects.add(key);
      renderSidebarList();
      return;
    }

    const pinBtn = e.target.closest("[data-pin-tid]");
    if (pinBtn) {
      e.stopPropagation();
      const tid = pinBtn.getAttribute("data-pin-tid");
      const t = state.threads.find((x) => x.id === tid);
      if (t) {
        const res = await apiFetch(`/api/threads/${tid}`, {
          method: "PATCH",
          body: { pinned: !t.pinned },
        });
        if (state.activeThread && state.activeThread.id === tid) state.activeThread = res.thread;
        await loadThreads();
      }
      return;
    }

    const moveBtn = e.target.closest("[data-move-tid]");
    if (moveBtn) {
      e.stopPropagation();
      openMoveProjectModal(moveBtn.getAttribute("data-move-tid"));
      return;
    }

    const delBtn = e.target.closest("[data-del-tid]");
    if (delBtn) {
      e.stopPropagation();
      const tid = delBtn.getAttribute("data-del-tid");
      if (confirm("Bu oturumu silmek istediğinize emin misiniz?")) {
        await apiFetch(`/api/threads/${tid}`, { method: "DELETE" });
        clearThreadQueue(tid);
        clearThreadDraft(tid);
        if (state.activeThread && state.activeThread.id === tid) {
          invalidatePendingThreadSelect();
          state.activeThread = null;
          state.messages = [];
          renderMessages();
          renderTopbar();
        }
        await loadThreads();
      }
      return;
    }

    const hubItem = e.target.closest("[data-tid]");
    if (hubItem) {
      await selectThread(hubItem.getAttribute("data-tid"));
    }
  };

  // Rename Thread Title
  document.getElementById("activeThreadTitle").onclick = async () => {
    if (!state.activeThread) return;
    const next = prompt("Başlığı düzenle:", state.activeThread.title);
    if (next && next.trim()) {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
        method: "PATCH",
        body: { title: next.trim() },
      });
      state.activeThread = data.thread;
      upsertThreadInList(data.thread);
      renderTopbar();
      renderSidebarList();
    }
  };

  document.getElementById("btnRefreshQuotas").onclick = () => loadQuotas(true);

  // MarkItDown / Docling Plugin Pills
  document.querySelectorAll(".plugin-pill").forEach((btn) => {
    btn.onclick = () => applyPluginToPendingAttachments(btn.dataset.plugin);
  });

  // File Attachment Button, Input, Chips & Paste
  const fileInp = document.getElementById("fileUploadInput");
  document.getElementById("btnAttachFile").onclick = () => fileInp.click();
  fileInp.onchange = () => {
    if (fileInp.files && fileInp.files.length) {
      uploadSelectedFiles(fileInp.files);
      fileInp.value = "";
    }
  };

  document.getElementById("attachmentStrip").onclick = (e) => {
    const rem = e.target.closest(".remove-att-btn");
    if (rem) {
      const uid = rem.dataset.uid;
      state.pendingAttachments = state.pendingAttachments.filter((x) => x.id !== uid);
      renderPendingAttachments();
      return;
    }
    const prev = e.target.closest(".preview-md-btn");
    if (prev) openMarkdownPreview(prev.dataset.uid);
  };

  document.getElementById("btnCloseMdPreview").onclick = () =>
    document.getElementById("mdPreviewModal").classList.add("hidden");

  // Drag & Drop anywhere in window
  let dragDepth = 0;
  const dropOverlay = document.getElementById("dropOverlay");
  window.addEventListener("dragenter", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
      e.preventDefault();
      dragDepth += 1;
      dropOverlay.classList.remove("hidden");
    }
  });
  window.addEventListener("dragover", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
      e.preventDefault();
    }
  });
  window.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) dropOverlay.classList.add("hidden");
  });
  window.addEventListener("drop", (e) => {
    dragDepth = 0;
    dropOverlay.classList.add("hidden");
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) {
      e.preventDefault();
      uploadSelectedFiles(e.dataTransfer.files);
    }
  });

  // Clipboard Ctrl+V image / file paste into prompt
  document.getElementById("promptInput").addEventListener("paste", (e) => {
    const items = e.clipboardData?.files;
    if (items && items.length) {
      e.preventDefault();
      uploadSelectedFiles(items);
    }
  });

  // Provider selector pills
  document.querySelectorAll(".provider-btn").forEach((btn) => {
    btn.onclick = async () => {
      state.selectedProvider = btn.getAttribute("data-provider");
      syncModelAndEffortForProvider(state.selectedProvider);
      renderComposerState();
      renderQuotas();
      if (state.activeThread) {
        const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
          method: "PATCH",
          body: {
            active_provider: state.selectedProvider,
            active_model: state.selectedModel,
            reasoning_effort: state.selectedEffort,
          },
        });
        state.activeThread = data.thread;
      }
    };
  });

  // Model & Thinking Effort selectors
  document.getElementById("modelSelect").onchange = async (e) => {
    const newModel = e.target.value;
    syncModelAndEffortForProvider(state.selectedProvider, newModel, null);
    renderComposerState();
    if (state.activeThread) {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
        method: "PATCH",
        body: {
          active_model: state.selectedModel,
          reasoning_effort: state.selectedEffort,
        },
      });
      state.activeThread = data.thread;
    }
  };

  document.getElementById("effortSelect").onchange = async (e) => {
    state.selectedEffort = e.target.value;
    state.providerPrefs[state.selectedProvider] = {
      model: state.selectedModel,
      effort: state.selectedEffort,
    };
    updateSwitchNotice();
    if (state.activeThread) {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
        method: "PATCH",
        body: { reasoning_effort: state.selectedEffort },
      });
      state.activeThread = data.thread;
    }
  };

  // Handoff strategy
  document.getElementById("handoffSelect").onchange = async (e) => {
    state.selectedStrategy = e.target.value;
    if (state.activeThread) {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
        method: "PATCH",
        body: { handoff_strategy: state.selectedStrategy },
      });
      state.activeThread = data.thread;
    }
  };

  // Approval Policy 3-option Popover (Onay iste / Benim için onayla / Tam erişim)
  const approvalBtn = document.getElementById("btnApprovalPolicy");
  const approvalPopover = document.getElementById("approvalPopover");
  const approvalLabel = document.getElementById("approvalPolicyLabel");
  const APPROVAL_LABELS = {
    ask: "Onay iste",
    auto: "Benim için onayla",
    full: "Tam erişim",
  };
  function syncApprovalPolicyUi() {
    const pol = APPROVAL_LABELS[state.approvalPolicy] ? state.approvalPolicy : "auto";
    state.approvalPolicy = pol;
    if (approvalLabel) approvalLabel.textContent = APPROVAL_LABELS[pol];
    if (approvalBtn) {
      approvalBtn.classList.toggle("policy-full", pol === "full");
      approvalBtn.classList.toggle("policy-ask", pol === "ask");
    }
    if (approvalPopover) {
      approvalPopover.querySelectorAll(".approval-option").forEach((opt) => {
        opt.classList.toggle("active", opt.dataset.policy === pol);
      });
    }
  }
  syncApprovalPolicyUi();
  if (approvalBtn && approvalPopover) {
    approvalBtn.onclick = (e) => {
      e.stopPropagation();
      approvalPopover.classList.toggle("hidden");
    };
    approvalPopover.onclick = (e) => {
      const opt = e.target.closest(".approval-option");
      if (!opt) return;
      state.approvalPolicy = opt.dataset.policy || "auto";
      localStorage.setItem("relay_approval_policy", state.approvalPolicy);
      syncApprovalPolicyUi();
      approvalPopover.classList.add("hidden");
    };
    document.addEventListener("click", (e) => {
      if (!approvalPopover.classList.contains("hidden") && !e.target.closest(".approval-menu-wrap")) {
        approvalPopover.classList.add("hidden");
      }
    });
  }

  // Textarea Enter & Auto-resize
  const promptInput = document.getElementById("promptInput");
  promptInput.addEventListener("input", () => {
    promptInput.style.height = "auto";
    const nextH = Math.min(promptInput.scrollHeight, 200);
    promptInput.style.height = nextH + "px";
    promptInput.style.overflowY = promptInput.scrollHeight > 200 ? "auto" : "hidden";
  });
  promptInput.addEventListener("keydown", (e) => {
    if (handleMentionKeydown(e, promptInput)) return;
    if (e.key === "Enter" && e.altKey) {
      e.preventDefault();
      const start = promptInput.selectionStart ?? promptInput.value.length;
      const end = promptInput.selectionEnd ?? promptInput.value.length;
      promptInput.value =
        promptInput.value.slice(0, start) + "\n" + promptInput.value.slice(end);
      promptInput.selectionStart = promptInput.selectionEnd = start + 1;
      promptInput.dispatchEvent(new Event("input"));
      return;
    }
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  document.getElementById("btnSend").onclick = () => sendMessage();
  document.getElementById("btnStop").onclick = async () => {
    if (state.activeThread) {
      await apiFetch(`/api/threads/${state.activeThread.id}/cancel`, { method: "POST" });
    }
  };

  // Copy code, local file links, Markdown preview & message actions inside messagesInner
  document.getElementById("messagesInner").onclick = async (e) => {
    const collapseBtn = e.target.closest("[data-toggle-collapse-mid]");
    if (collapseBtn) {
      e.preventDefault();
      const mid = collapseBtn.dataset.toggleCollapseMid;
      const msgObj = state.messages.find((m) => m.id === mid);
      if (msgObj) {
        const rawText = String(msgObj.content || "");
        const lineCount = rawText ? rawText.split("\n").length : 0;
        const defaultCollapsed =
          msgObj.role === "user" && (rawText.length > 420 || lineCount > 7);
        const currentlyCollapsed =
          state.collapsedMsgIds.has(mid) ||
          (defaultCollapsed && !state.expandedMsgIds.has(mid));
        if (currentlyCollapsed) {
          state.collapsedMsgIds.delete(mid);
          state.expandedMsgIds.add(mid);
        } else {
          state.expandedMsgIds.delete(mid);
          state.collapsedMsgIds.add(mid);
        }
        const sc = document.getElementById("messagesScroll");
        const prevScroll = sc ? sc.scrollTop : 0;
        renderMessages(false);
        if (sc) sc.scrollTop = prevScroll;
      }
      return;
    }
    const uncompactBtn = e.target.closest("[data-uncompact]");
    if (uncompactBtn && state.activeThread) {
      e.preventDefault();
      try {
        await apiFetch(`/api/threads/${state.activeThread.id}/uncompact`, { method: "POST" });
        await selectThread(state.activeThread.id);
      } catch (err) {
        alert(`Sıkıştırma geri alınamadı: ${err.message}`);
      }
      return;
    }
    const _openRemoteFileSync = (targetPath) => {
      if (!state.activeThread?.id || !targetPath) return false;
      const isLocal =
        typeof state.isLocalClient === "boolean"
          ? state.isLocalClient
          : ["localhost", "127.0.0.1", "::1", "[::1]"].includes((location.hostname || "").toLowerCase());
      if (isLocal) return false;
      // Open synchronously inside click gesture so iOS/Safari never blocks the popup!
      window.open(
        `/api/threads/${encodeURIComponent(state.activeThread.id)}/file?path=${encodeURIComponent(targetPath)}`,
        "_blank",
        "noopener"
      );
      return true;
    };
    const revealLink = e.target.closest("[data-revealpath]");
    if (revealLink) {
      e.preventDefault();
      const targetPath = revealLink.getAttribute("data-revealpath");
      const isDirLink =
        revealLink.classList.contains("local-dir-link") ||
        String(revealLink.textContent || "").trim().startsWith("📁");
      const isLocal =
        typeof state.isLocalClient === "boolean"
          ? state.isLocalClient
          : ["localhost", "127.0.0.1", "::1", "[::1]"].includes((location.hostname || "").toLowerCase());
      if (!isLocal && isDirLink) {
        alert(`Klasör konumu (${targetPath}) yalnızca ana bilgisayarda Windows Gezgini ile açılabilir.`);
        return;
      }
      if (_openRemoteFileSync(targetPath)) return;
      try {
        await apiFetch("/api/fs/open", {
          method: "POST",
          body: {
            path: targetPath,
            action: "reveal",
            thread_id: state.activeThread?.id || null,
            project_path: state.activeThread?.project_path || null,
          },
        });
      } catch (err) {
        alert(`Dosya konumu açılamadı: ${err.message}`);
      }
      return;
    }
    const openLink = e.target.closest("[data-openpath]");
    if (openLink) {
      e.preventDefault();
      const targetPath = openLink.getAttribute("data-openpath");
      const wrapReveal = openLink.closest(".local-file-wrap")?.querySelector("[data-revealpath]");
      const isDirWrap = Boolean(
        wrapReveal &&
          (wrapReveal.classList.contains("local-dir-link") ||
            String(wrapReveal.textContent || "").trim().startsWith("📁"))
      );
      const isLocal =
        typeof state.isLocalClient === "boolean"
          ? state.isLocalClient
          : ["localhost", "127.0.0.1", "::1", "[::1]"].includes((location.hostname || "").toLowerCase());
      if (!isLocal && isDirWrap) {
        alert(`Klasör konumu (${targetPath}) yalnızca ana bilgisayarda Windows Gezgini ile açılabilir.`);
        return;
      }
      if (_openRemoteFileSync(targetPath)) return;
      try {
        await apiFetch("/api/fs/open", {
          method: "POST",
          body: {
            path: targetPath,
            action: "open",
            thread_id: state.activeThread?.id || null,
            project_path: state.activeThread?.project_path || null,
          },
        });
      } catch (err) {
        alert(`Dosya açılamadı: ${err.message}`);
      }
      return;
    }
    const previewArtBtn = e.target.closest(".preview-artifact-btn");
    if (previewArtBtn) {
      const code = decodeURIComponent(previewArtBtn.getAttribute("data-artifact-code") || "");
      const lang = previewArtBtn.getAttribute("data-artifact-lang") || "html";
      openArtifactPreview(code, lang);
      return;
    }
    const toggleSplitBtn = e.target.closest("[data-toggle-multi-split]");
    if (toggleSplitBtn) {
      toggleMultiSplitEnabled();
      renderMessages(false);
      return;
    }
    const forkBtn = e.target.closest("[data-fork-mid]");
    if (forkBtn && state.activeThread) {
      await forkThreadFromMessage(forkBtn.getAttribute("data-fork-mid"), { loadThreads, selectThread });
      return;
    }
    const cpBtn = e.target.closest("[data-restore-cp-mid]");
    if (cpBtn && state.activeThread) {
      await restoreMessageCheckpoint(cpBtn.getAttribute("data-restore-cp-mid"), { refreshDiff });
      return;
    }
    const copyBtn = e.target.closest(".copy-code-btn");
    if (copyBtn) {
      const code = decodeURIComponent(copyBtn.getAttribute("data-code") || "");
      navigator.clipboard.writeText(code);
      copyBtn.textContent = "Kopyalandı ✓";
      setTimeout(() => (copyBtn.textContent = "Kopyala"), 1500);
      return;
    }
    const prevBtn = e.target.closest(".preview-md-btn");
    if (prevBtn) {
      openMarkdownPreview(prevBtn.dataset.uid);
      return;
    }
    const copyMsgBtn = e.target.closest("[data-copy-mid]");
    if (copyMsgBtn) {
      const mid = copyMsgBtn.getAttribute("data-copy-mid");
      const m = state.messages.find((x) => x.id === mid);
      if (m) {
        navigator.clipboard.writeText(m.content || "");
        copyMsgBtn.textContent = "✓ Kopyalandı";
        setTimeout(() => (copyMsgBtn.textContent = "📋 Kopyala"), 1400);
      }
      return;
    }
    const delMsgBtn = e.target.closest("[data-del-mid]");
    if (delMsgBtn && state.activeThread) {
      const mid = delMsgBtn.getAttribute("data-del-mid");
      if (confirm("Bu mesajı silmek istiyor musunuz?")) {
        await apiFetch(`/api/threads/${state.activeThread.id}/messages/${mid}`, { method: "DELETE" });
        state.messages = state.messages.filter((x) => x.id !== mid);
        renderMessages(false);
      }
      return;
    }
    const memBtn = e.target.closest("[data-mem-mid]");
    if (memBtn && state.activeThread) {
      const mid = memBtn.getAttribute("data-mem-mid");
      const m = state.messages.find((x) => x.id === mid);
      const selTxt = (window.getSelection?.()?.toString() || "").trim();
      const prefill = selTxt || (m?.content || "").replace(/\s+/g, " ").trim().slice(0, 260);
      openMemoryModal(prefill, state.selectedProjectName ? "project" : "global");
      return;
    }
    const openMemPill = e.target.closest("[data-open-memory-pill]");
    if (openMemPill) {
      openMemoryModal();
      return;
    }
    const starBtn = e.target.closest("[data-star-mid]");
    if (starBtn && state.activeThread) {
      await toggleMessageFlag(starBtn.getAttribute("data-star-mid"), "is_starred", renderMessages);
      return;
    }
    const pinBtn = e.target.closest("[data-pin-mid]");
    if (pinBtn && state.activeThread) {
      await toggleMessageFlag(pinBtn.getAttribute("data-pin-mid"), "is_pinned", renderMessages);
      return;
    }
    const otherTrigger = e.target.closest("[data-other-ai-trigger]");
    if (otherTrigger) {
      e.stopPropagation();
      const mid = otherTrigger.getAttribute("data-other-ai-trigger");
      const pop = document.querySelector(`[data-other-ai-popover="${CSS.escape(mid)}"]`);
      document.querySelectorAll(".mini-ai-popover").forEach((p) => {
        if (p !== pop) p.classList.add("hidden");
      });
      if (pop) pop.classList.toggle("hidden");
      return;
    }
    const retryBtn = e.target.closest("[data-retry-mid]");
    if (retryBtn && state.activeThread) {
      const mid = retryBtn.getAttribute("data-retry-mid");
      const targetProv = retryBtn.getAttribute("data-retry-prov");
      document.querySelectorAll(".mini-ai-popover").forEach((p) => p.classList.add("hidden"));
      const idx = state.messages.findIndex((x) => x.id === mid);
      const prevUser = [...state.messages.slice(0, idx)].reverse().find((x) => x.role === "user");
      if (prevUser && targetProv) {
        await sendMessage(prevUser.content, targetProv);
      }
      return;
    }
    const synthTrigger = e.target.closest("[data-synth-mode]");
    if (synthTrigger) {
      e.stopPropagation();
      const bar = synthTrigger.closest(".multi-synth-bar");
      const pop = bar?.querySelector("[data-synth-popover]");
      if (bar && pop) {
        const mode = synthTrigger.getAttribute("data-synth-mode");
        const prevMode = pop.getAttribute("data-active-mode");
        const wasOpen = !pop.classList.contains("hidden");
        document.querySelectorAll(".mini-ai-popover").forEach((p) => p.classList.add("hidden"));
        if (!wasOpen || prevMode !== mode) {
          pop.setAttribute("data-active-mode", mode);
          pop.setAttribute("data-active-ids", synthTrigger.getAttribute("data-synth-ids") || "");
          pop.classList.remove("hidden");
        }
      }
      return;
    }
    const synthRunBtn = e.target.closest("[data-synth-run-prov]");
    if (synthRunBtn && state.activeThread) {
      const targetProv = synthRunBtn.getAttribute("data-synth-run-prov");
      const pop = synthRunBtn.closest("[data-synth-popover]");
      const mode = pop?.getAttribute("data-active-mode") || "synthesize";
      const ids = (pop?.getAttribute("data-active-ids") || "").split(",").filter(Boolean);
      document.querySelectorAll(".mini-ai-popover").forEach((p) => p.classList.add("hidden"));
      const groupMsgs = ids
        .map((id) => state.messages.find((m) => m.id === id))
        .filter(Boolean);
      const promptSynth = buildSynthesisPrompt(mode, groupMsgs);
      await sendMessage(promptSynth, targetProv);
      return;
    }
    const regenBtn = e.target.closest("[data-regen-mid]");
    if (regenBtn && state.activeThread) {
      const mid = regenBtn.getAttribute("data-regen-mid");
      const idx = state.messages.findIndex((x) => x.id === mid);
      const prevUser = [...state.messages.slice(0, idx)].reverse().find((x) => x.role === "user");
      if (prevUser) {
        await sendMessage(prevUser.content, state.messages[idx]?.provider || state.selectedProvider);
      }
      return;
    }
    const verifyBtn = e.target.closest("[data-verify-mid]");
    if (verifyBtn && state.activeThread) {
      const targetProv = verifyBtn.getAttribute("data-verify-prov");
      document.querySelectorAll(".mini-ai-popover").forEach((p) => p.classList.add("hidden"));
      const promptVerify =
        "Yukarıdaki son yanıtı bağımsız olarak kontrol et: matematiksel işlemler, formüller, mantık ve teknik doğruluk açısından bir hata veya eksik var mı? Varsa net şekilde düzelt, doğruysa kısaca onayla.";
      await sendMessage(promptVerify, targetProv);
      return;
    }
  };

  // Automatic infinite upward scroll for older messages (ONLY when user actively scrolls UP!)
  const msgScrollEl = document.getElementById("messagesScroll");
  if (msgScrollEl) {
    msgScrollEl.addEventListener(
      "scroll",
      () => {
        const currTop = msgScrollEl.scrollTop;
        const scrollingUp = currTop < state._lastMsgScrollTop;
        state._lastMsgScrollTop = currTop;
        if (Date.now() < state._suppressScrollLoadUntil) return;
        if (scrollingUp && currTop < 140 && state.visibleMessageCount < state.messages.length) {
          loadOlderMessagesOnScroll();
        }
        updateActiveMinimapDot();
      },
      { passive: true }
    );
  }

  // Automatic infinite downward scroll for sidebar recent chats (initial 40 -> +40 on scroll)
  const sidebarListEl = document.getElementById("threadList");
  if (sidebarListEl) {
    sidebarListEl.addEventListener(
      "scroll",
      () => {
        const searchVal = (document.getElementById("searchInput")?.value || "").trim();
        if (searchVal) return;
        const nearBottom =
          sidebarListEl.scrollHeight - sidebarListEl.scrollTop - sidebarListEl.clientHeight < 140;
        if (nearBottom && state.sidebarVisibleRecent < state.threads.length) {
          const prevScroll = sidebarListEl.scrollTop;
          state.sidebarVisibleRecent += 40;
          renderSidebarList();
          sidebarListEl.scrollTop = prevScroll;
        }
      },
      { passive: true }
    );
  }

  // Diff Drawer
  document.getElementById("btnToggleDiff").onclick = () => {
    state.diffOpen = !state.diffOpen;
    document.getElementById("diffDrawer").classList.toggle("hidden", !state.diffOpen);
    if (state.diffOpen) refreshDiff();
  };
  document.getElementById("btnCloseDiff").onclick = closeDiffDrawer;
  document.getElementById("btnRefreshDiff").onclick = refreshDiff;
  document.getElementById("btnResetBaseline").onclick = async () => {
    if (!state.activeThread) return;
    await apiFetch(`/api/threads/${state.activeThread.id}/diff/reset`, { method: "POST" });
    await refreshDiff();
  };

  // Live Interactive Approval Request buttons (✓ İzin Ver / ✕ Reddet)
  const approvalReqBar = document.getElementById("approvalRequestsBar");
  if (approvalReqBar) {
    approvalReqBar.onclick = async (e) => {
      const btn = e.target.closest("[data-approve-id]");
      if (!btn) return;
      const aid = btn.dataset.approveId;
      const dec = btn.dataset.approveDec || "decline";
      btn.disabled = true;
      try {
        await apiFetch(`/api/approvals/${encodeURIComponent(aid)}`, {
          method: "POST",
          body: { decision: dec },
        });
      } catch (err) {
        const msg = String(err?.message || "");
        if (msg.includes("410") || msg.includes("süresi dolmuş")) {
          alert("Bu onay isteğinin süresi dolmuş veya zaten yanıtlanmış.");
        } else {
          btn.disabled = false;
          alert(`Onay gönderilemedi: ${msg || "Bağlantı hatası"}`);
          return;
        }
      }
      state.pendingApprovals = state.pendingApprovals.filter((a) => a.id !== aid);
      closeTrackedNotification(`approval-${aid}`);
      renderPendingApprovals();
    };
  }

  // Right Collapsible Overview Panel
  const btnToggleOverview = document.getElementById("btnToggleOverview");
  const btnCloseOverview = document.getElementById("btnCloseOverview");
  const overviewBody = document.getElementById("overviewBody");
  function setOverviewOpen(open) {
    state.overviewOpen = Boolean(open);
    localStorage.setItem("relay_overview_open", state.overviewOpen ? "1" : "0");
    renderOverviewPanel();
  }
  if (btnToggleOverview) btnToggleOverview.onclick = () => setOverviewOpen(!state.overviewOpen);
  if (btnCloseOverview) btnCloseOverview.onclick = () => setOverviewOpen(false);
  if (overviewBody) {
    overviewBody.onclick = async (e) => {
      const toggleEl = e.target.closest("[data-ov-toggle]");
      if (toggleEl) {
        if (toggleEl.dataset.ovToggle === "uploads") {
          state.overviewShowAllUploads = !state.overviewShowAllUploads;
        } else if (toggleEl.dataset.ovToggle === "steps") {
          state.overviewShowAllSteps = !state.overviewShowAllSteps;
        }
        renderOverviewPanel();
        return;
      }
      const previewEl = e.target.closest("[data-ov-preview]");
      if (previewEl) {
        openMarkdownPreview(previewEl.dataset.ovPreview);
        return;
      }
      const revealEl = e.target.closest("[data-ov-reveal]");
      if (revealEl) {
        try {
          await apiFetch("/api/fs/open", {
            method: "POST",
            body: { path: revealEl.dataset.ovReveal, action: "reveal" },
          });
        } catch (err) {
          alert(`Dosya konumu açılamadı: ${err.message}`);
        }
        return;
      }
      const jumpEl = e.target.closest("[data-ov-jump]");
      if (jumpEl) {
        const card = document.querySelector(`[data-msgid="${CSS.escape(jumpEl.dataset.ovJump)}"]`);
        if (card) scrollMessageCardIntoView(card, "center");
        return;
      }
      const actEl = e.target.closest("[data-ov-action]");
      if (actEl) {
        const act = actEl.dataset.ovAction;
        if (act === "files") {
          if (state.selectedMode === "agent") {
            state.diffOpen = !state.diffOpen;
            document.getElementById("diffDrawer").classList.toggle("hidden", !state.diffOpen);
            if (state.diffOpen) refreshDiff();
          } else {
            document.getElementById("btnExportModal")?.click();
          }
        } else if (act === "plugins") {
          openHealthModal();
        } else if (act === "summary") {
          document.getElementById("btnSummaryModal")?.click();
        }
      }
    };
  }
  renderOverviewPanel();

  // Auto-Update Controls
  const updateBannerBtn = document.getElementById("btnUpdateBanner");
  if (updateBannerBtn) updateBannerBtn.onclick = applyAppUpdate;
  const checkUpdateBtn = document.getElementById("btnCheckUpdate");
  if (checkUpdateBtn) checkUpdateBtn.onclick = () => checkForAppUpdate(false);
  const applyUpdateBtn = document.getElementById("btnApplyUpdate");
  if (applyUpdateBtn) applyUpdateBtn.onclick = applyAppUpdate;
  const saveUpdateCfgBtn = document.getElementById("btnSaveUpdateConfig");
  if (saveUpdateCfgBtn) {
    saveUpdateCfgBtn.onclick = async () => {
      const repo = document.getElementById("updateRepoInput").value.trim();
      const tokenVal = document.getElementById("updateTokenInput").value.trim();
      const body = { repo };
      if (tokenVal) body.token = tokenVal;
      await apiFetch("/api/update/config", { method: "POST", body });
      document.getElementById("updateTokenInput").value = "";
      await loadUpdateStatus(false);
      await checkForAppUpdate(false);
    };
  }

  // Health Modal
  document.getElementById("healthStrip").onclick = openHealthModal;
  document.getElementById("btnCloseHealth").onclick = () =>
    document.getElementById("healthModal").classList.add("hidden");
  document.getElementById("btnRescanHealth").onclick = openHealthModal;
  document.getElementById("healthCardsContainer").onclick = async (e) => {
    const copyCmd = e.target.closest(".copy-cmd-btn");
    if (copyCmd) {
      navigator.clipboard.writeText(copyCmd.dataset.cmd || "");
      copyCmd.textContent = "Kopyalandı ✓";
      setTimeout(() => (copyCmd.textContent = "Kopyala"), 1500);
      return;
    }
    const saveBin = e.target.closest(".save-bin-btn");
    if (saveBin) {
      const prov = saveBin.dataset.prov;
      const inp = document.querySelector(`.custom-bin-input[data-prov="${prov}"]`);
      await apiFetch("/api/providers/settings", {
        method: "POST",
        body: { provider: prov, custom_path: inp ? inp.value : "" },
      });
      await openHealthModal();
    }
  };

  // Folder Picker Modal
  document.getElementById("btnPickFolder").onclick = () => {
    state.folderPickerIntent = "bind";
    openFolderModal();
  };
  document.getElementById("btnCloseFolder").onclick = () =>
    document.getElementById("folderModal").classList.add("hidden");
  document.getElementById("btnCancelFolder").onclick = () =>
    document.getElementById("folderModal").classList.add("hidden");
  document.getElementById("btnGoFolderInput").onclick = () =>
    navigateFolderBrowser(document.getElementById("folderCurrentInput").value);
  document.getElementById("btnUpFolder").onclick = (e) => {
    if (e.currentTarget.dataset.parent) {
      navigateFolderBrowser(e.currentTarget.dataset.parent);
    }
  };
  document.getElementById("folderShortcuts").onclick = (e) => {
    const b = e.target.closest(".folder-shortcut-btn");
    if (b) navigateFolderBrowser(b.dataset.path);
  };
  document.getElementById("folderDirList").onclick = (e) => {
    const r = e.target.closest(".dir-row");
    if (r) navigateFolderBrowser(r.dataset.path);
  };
  document.getElementById("btnCreateSubfolder").onclick = async () => {
    const nameInp = document.getElementById("newFolderNameInput");
    const name = nameInp.value.trim();
    if (!name) return;
    const res = await apiFetch("/api/fs/mkdir", {
      method: "POST",
      body: { parent: state.folderBrowserCurrent, name },
    });
    nameInp.value = "";
    await navigateFolderBrowser(res.path);
  };
  document.getElementById("btnConfirmFolder").onclick = async () => {
    const chosenPath = state.folderBrowserCurrent;
    const folderName =
      chosenPath.replace(/\\/g, "/").split("/").filter(Boolean).pop() || "Proje";
    document.getElementById("folderModal").classList.add("hidden");

    if (state.folderPickerIntent === "project_modal_path") {
      document.getElementById("projPathInput").value = chosenPath;
      return;
    }

    if (state.folderPickerIntent === "new_project") {
      const data = await apiFetch("/api/projects", {
        method: "POST",
        body: { name: folderName, path: chosenPath },
      });
      await loadThreads();
      invalidatePendingThreadSelect();
      state.activeThread = null;
      state.messages = [];
      state.selectedMode = "agent";
      state.selectedProjectName = data.project.name;
      state.selectedProjectPath = data.project.path;
      state.sidebarView = "projects";
      updateSidebarTabUi();
      renderSidebarList();
      renderTopbar();
      renderComposerState();
      renderMessages();
      document.getElementById("promptInput").focus();
      return;
    }

    state.selectedProjectPath = chosenPath;
    if (!state.selectedProjectName) {
      state.selectedProjectName = folderName;
    }
    state.selectedMode = "agent";
    if (state.activeThread) {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
        method: "PATCH",
        body: {
          mode: "agent",
          project_path: state.selectedProjectPath,
          project_name: state.selectedProjectName,
        },
      });
      state.activeThread = data.thread;
      upsertThreadInList(data.thread);
      renderSidebarList();
      refreshDiff();
    }
    renderTopbar();
    renderComposerState();
  };

  // Quick Compact Suggestion & Voice & Slash Menu
  const quickCompactBtn = document.getElementById("btnQuickCompact");
  if (quickCompactBtn) quickCompactBtn.onclick = () => openCompactModal("");

  const voiceBtn = document.getElementById("btnVoiceInput");
  if (voiceBtn) voiceBtn.onclick = toggleVoiceInput;

  const promptEl = document.getElementById("promptInput");
  promptEl.addEventListener("input", () => renderSlashMenu(promptEl.value));
  document.getElementById("slashMenu").onclick = (e) => {
    const item = e.target.closest("[data-slash-cmd]");
    if (!item) return;
    const cmd = item.getAttribute("data-slash-cmd");
    promptEl.value = cmd + " ";
    document.getElementById("slashMenu").classList.add("hidden");
    promptEl.focus();
  };

  // Export Modal
  document.getElementById("btnExportModal").onclick = () =>
    document.getElementById("exportModal").classList.remove("hidden");
  document.getElementById("btnCloseExportModal").onclick = () =>
    document.getElementById("exportModal").classList.add("hidden");
  document.getElementById("btnExportMarkdown").onclick = exportThreadMarkdown;
  document.getElementById("btnExportPdf").onclick = exportThreadPdf;

  // Project Create / Custom Instructions Modal
  document.getElementById("btnCloseProjectModal").onclick = () =>
    document.getElementById("projectModal").classList.add("hidden");
  document.getElementById("btnCancelProjectModal").onclick = () =>
    document.getElementById("projectModal").classList.add("hidden");
  document.getElementById("btnBrowseProjPath").onclick = () => {
    state.folderPickerIntent = "project_modal_path";
    openFolderModal(document.getElementById("projPathInput").value || "");
  };
  document.getElementById("btnSaveProjectModal").onclick = async () => {
    const name = document.getElementById("projNameInput").value.trim();
    const pathVal = document.getElementById("projPathInput").value.trim() || null;
    const instrVal = document.getElementById("projInstructionsInput").value.trim() || null;
    if (!name) {
      alert("Lütfen bir proje veya ders adı girin.");
      return;
    }
    if (state.editingProjectId) {
      await apiFetch(`/api/projects/${state.editingProjectId}`, {
        method: "PATCH",
        body: { name, path: pathVal, custom_instructions: instrVal },
      });
    } else {
      const created = await apiFetch("/api/projects", {
        method: "POST",
        body: { name, path: pathVal },
      });
      if (instrVal && created.project?.id) {
        await apiFetch(`/api/projects/${created.project.id}`, {
          method: "PATCH",
          body: { custom_instructions: instrVal },
        });
      }
    }
    document.getElementById("projectModal").classList.add("hidden");
    await loadThreads();
  };
  document.getElementById("btnDeleteProject").onclick = async () => {
    if (!state.editingProjectId) return;
    if (!confirm("Bu projeyi silmek istiyor musunuz? (İçindeki sohbetler silinmez, Yakın zamanlılara taşınır.)")) return;
    await apiFetch(`/api/projects/${state.editingProjectId}`, { method: "DELETE" });
    document.getElementById("projectModal").classList.add("hidden");
    await loadThreads();
  };

  // Move Chat to Project Modal
  document.getElementById("btnCloseMoveModal").onclick = () =>
    document.getElementById("moveProjectModal").classList.add("hidden");
  document.getElementById("moveProjectList").onclick = async (e) => {
    const btn = e.target.closest("[data-assign-proj]");
    if (!btn || !state.movingThreadId) return;
    const pName = btn.getAttribute("data-assign-proj") || null;
    const pPath = btn.getAttribute("data-assign-path") || null;
    const res = await apiFetch(`/api/threads/${state.movingThreadId}`, {
      method: "PATCH",
      body: {
        project_name: pName,
        project_path: pPath,
        mode: pPath ? "agent" : "chat",
      },
    });
    if (state.activeThread && state.activeThread.id === state.movingThreadId) {
      state.activeThread = res.thread;
      state.selectedProjectName = res.thread.project_name;
      state.selectedProjectPath = res.thread.project_path;
      state.selectedMode = res.thread.mode;
      renderTopbar();
      renderComposerState();
    }
    document.getElementById("moveProjectModal").classList.add("hidden");
    await loadThreads();
  };

  // Appearance (5 Themes + 3 Font Sizes) & Templates
  document.getElementById("themePickerGrid").onclick = (e) => {
    const chip = e.target.closest(".theme-chip");
    if (chip) applyAppearance(chip.dataset.theme, state.fontSize);
  };
  document.querySelectorAll(".font-size-btn").forEach((b) => {
    b.onclick = () => applyAppearance(state.theme, b.dataset.fontsize);
  });
  const compactSel = document.getElementById("compactThresholdSelect");
  if (compactSel) {
    compactSel.value = String(state.compactThreshold);
    compactSel.onchange = () => {
      state.compactThreshold = Number(compactSel.value || 0);
      localStorage.setItem("aihub_compact_threshold", String(state.compactThreshold));
      updateContextTokenCounter();
    };
  }
  const chkNotify = document.getElementById("chkNotifyReplies");
  const btnTestNotify = document.getElementById("btnTestNotification");
  updateNotificationStatusUi();
  if (chkNotify) {
    chkNotify.onchange = async () => {
      state.notifyEnabled = chkNotify.checked;
      localStorage.setItem("relay_notify_enabled", state.notifyEnabled ? "1" : "0");
      if (state.notifyEnabled) await ensureNotificationPermission();
      updateNotificationStatusUi();
    };
  }
  if (btnTestNotify) {
    btnTestNotify.onclick = async () => {
      state.notifyEnabled = true;
      localStorage.setItem("relay_notify_enabled", "1");
      const ok = await ensureNotificationPermission();
      updateNotificationStatusUi();
      const st = document.getElementById("notifyPermStatus");
      if (ok) {
        const res = await showReplyNotification(
          {
            thread_id: state.activeThread?.id,
            thread: { title: state.activeThread?.title || "Relay Bildirim Testi", active_provider: state.selectedProvider },
            message: { id: `test-${Date.now()}`, provider: state.selectedProvider, content: "Windows bildirimleri başarıyla çalışıyor!" },
          },
          true
        );
        if (st) {
          if (res && res.ok) {
            st.textContent = "✓ Test bildirimi Windows'a gönderildi (görmediyseniz Windows Rahatsız Etme ayarını kontrol edin)";
          } else {
            st.textContent = `⚠ Gönderilemedi (${res?.error || "bilinmeyen hata"})`;
          }
        }
      } else {
        alert("Tarayıcı bildirim izni verilmedi. Adres çubuğundaki kilit/ayar simgesinden Bildirimler'i 'İzin Ver' yapın.");
      }
    };
  }
  document.getElementById("btnAddTemplate").onclick = async () => {
    let cmd = document.getElementById("tplCmdInput").value.trim().toLowerCase();
    const promptTxt = document.getElementById("tplPromptInput").value.trim();
    if (!cmd || !promptTxt) return;
    if (!cmd.startsWith("/")) cmd = "/" + cmd;
    const next = [...state.templates.filter((t) => t.cmd !== cmd), { cmd, title: cmd, prompt: promptTxt }];
    const data = await apiFetch("/api/templates", { method: "POST", body: { templates: next } });
    state.templates = data.templates || [];
    document.getElementById("tplCmdInput").value = "";
    document.getElementById("tplPromptInput").value = "";
    renderTemplatesList();
  };
  document.getElementById("templatesList").onclick = async (e) => {
    const del = e.target.closest(".del-tpl-btn");
    if (!del) return;
    const idx = Number(del.dataset.tplIdx);
    const next = state.templates.filter((_, i) => i !== idx);
    const data = await apiFetch("/api/templates", { method: "POST", body: { templates: next } });
    state.templates = data.templates || [];
    renderTemplatesList();
  };

  // Command Palette (Ctrl+K) & Global Keyboard Shortcuts
  document.getElementById("btnCloseCmdPalette").onclick = () =>
    document.getElementById("cmdPaletteModal").classList.add("hidden");
  document.getElementById("cmdPaletteInput").oninput = (e) => renderCmdPalette(e.target.value);
  document.getElementById("cmdPaletteResults").onclick = async (e) => {
    const act = e.target.closest("[data-pal-action]");
    const tidEl = e.target.closest("[data-pal-tid]");
    document.getElementById("cmdPaletteModal").classList.add("hidden");
    if (tidEl) {
      await selectThread(tidEl.getAttribute("data-pal-tid"));
      return;
    }
    if (act) {
      const a = act.getAttribute("data-pal-action");
      if (a === "cmd:new_chat") startNewChatFlow();
      else if (a === "cmd:new_proj") startNewProjectFlow();
      else if (a === "cmd:compact") openCompactModal("");
      else if (a === "cmd:export") document.getElementById("exportModal").classList.remove("hidden");
      else if (a === "cmd:settings") openHealthModal();
    }
  };

  window.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openCmdPalette();
    } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "f") {
      if (state.activeThread && state.messages.length) {
        e.preventDefault();
        openChatSearch(false, renderMessages);
      }
    } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "n") {
      e.preventDefault();
      startNewChatFlow();
    } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === "c") {
      e.preventDefault();
      openCompactModal("");
    } else if (e.altKey && ["1", "2", "3"].includes(e.key)) {
      e.preventDefault();
      const map = { "1": "gemini", "2": "claude", "3": "codex" };
      const pBtn = document.querySelector(`.provider-btn[data-provider="${map[e.key]}"]`);
      if (pBtn) pBtn.click();
    } else if (e.key === "Escape") {
      if (state.chatSearchOpen) {
        closeChatSearch();
      }
      document.querySelectorAll(".mini-ai-popover").forEach((p) => p.classList.add("hidden"));
      ["cmdPaletteModal", "exportModal", "moveProjectModal", "projectModal", "mdPreviewModal", "autopilotPlanModal", "memoryModal", "compactModal"].forEach((id) => {
        const m = document.getElementById(id);
        if (m) m.classList.add("hidden");
      });
      hideMentionMenu();
      state.autopilotModalOpen = false;
      const sm = document.getElementById("slashMenu");
      if (sm) sm.classList.add("hidden");
    }
  });

  // Close inline popovers on outside click
  const closeAllMinimalPopovers = (exceptId = null) => {
    ["quotaPanel", "topbarMoreMenu", "composerPlusMenu", "approvalPopover"].forEach((id) => {
      if (id === exceptId) return;
      const el = document.getElementById(id);
      if (el) el.classList.add("hidden");
    });
    const plusBtn = document.getElementById("btnComposerPlus");
    if (plusBtn && exceptId !== "composerPlusMenu") plusBtn.classList.remove("open");
  };

  const btnQuotaPill = document.getElementById("btnQuotaPill");
  if (btnQuotaPill) {
    btnQuotaPill.onclick = (e) => {
      e.stopPropagation();
      const panel = document.getElementById("quotaPanel");
      if (!panel) return;
      const opening = panel.classList.contains("hidden");
      closeAllMinimalPopovers(opening ? "quotaPanel" : null);
      panel.classList.toggle("hidden", !opening);
    };
  }

  const btnTopbarMore = document.getElementById("btnTopbarMore");
  const topbarMoreMenu = document.getElementById("topbarMoreMenu");
  if (btnTopbarMore && topbarMoreMenu) {
    btnTopbarMore.onclick = (e) => {
      e.stopPropagation();
      const opening = topbarMoreMenu.classList.contains("hidden");
      closeAllMinimalPopovers(opening ? "topbarMoreMenu" : null);
      topbarMoreMenu.classList.toggle("hidden", !opening);
    };
    topbarMoreMenu.addEventListener("click", () => {
      topbarMoreMenu.classList.add("hidden");
    });
  }

  const btnComposerPlus = document.getElementById("btnComposerPlus");
  const composerPlusMenu = document.getElementById("composerPlusMenu");
  if (btnComposerPlus && composerPlusMenu) {
    btnComposerPlus.onclick = (e) => {
      e.stopPropagation();
      const opening = composerPlusMenu.classList.contains("hidden");
      closeAllMinimalPopovers(opening ? "composerPlusMenu" : null);
      composerPlusMenu.classList.toggle("hidden", !opening);
      btnComposerPlus.classList.toggle("open", opening);
    };
    composerPlusMenu.addEventListener("click", (e) => {
      if (e.target.closest(".plus-menu-item")) {
        composerPlusMenu.classList.add("hidden");
        btnComposerPlus.classList.remove("open");
      }
    });
  }

  // Active Feature Chips dismiss handler
  const featChips = document.getElementById("activeFeatureChips");
  if (featChips) {
    featChips.onclick = (e) => {
      const btn = e.target.closest("[data-dismiss-feat]");
      if (!btn) return;
      const which = btn.getAttribute("data-dismiss-feat");
      if (which === "plugin") {
        state.activePlugin = "raw";
        renderPluginToolbar();
      } else if (which === "autopilot") {
        state.autopilotMode = false;
        renderAutopilotConfigBar();
        renderFeatureBars();
      } else if (which === "multi") {
        state.multiSendMode = false;
        renderFeatureBars();
      } else if (which === "schedule") {
        state.scheduleMode = false;
        renderFeatureBars();
      }
    };
  }

  document.addEventListener("click", (e) => {
    if (!e.target.closest(".mini-ai-menu-wrap") && !e.target.closest(".multi-synth-bar")) {
      document.querySelectorAll(".mini-ai-popover").forEach((p) => p.classList.add("hidden"));
    }
    if (
      !e.target.closest(".topbar-popover-wrap") &&
      !e.target.closest(".composer-plus-wrap") &&
      !e.target.closest(".approval-menu-wrap")
    ) {
      closeAllMinimalPopovers();
    }
  });

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeAllMinimalPopovers();
    }
  });

  // In-Chat Search Bar (Ctrl+F)
  const btnChatSearch = document.getElementById("btnChatSearch");
  if (btnChatSearch) {
    btnChatSearch.onclick = () => {
      if (state.chatSearchOpen) closeChatSearch();
      else openChatSearch(false, renderMessages);
    };
  }
  const chatSearchInput = document.getElementById("chatSearchInput");
  if (chatSearchInput) {
    chatSearchInput.addEventListener("input", () => scheduleChatSearch(chatSearchInput.value, renderMessages));
    chatSearchInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        navigateChatSearch(e.shiftKey ? -1 : 1, renderMessages);
      } else if (e.key === "Escape") {
        e.preventDefault();
        closeChatSearch();
      }
    });
  }
  const btnSearchPrev = document.getElementById("btnChatSearchPrev");
  if (btnSearchPrev) btnSearchPrev.onclick = () => navigateChatSearch(-1, renderMessages);
  const btnSearchNext = document.getElementById("btnChatSearchNext");
  if (btnSearchNext) btnSearchNext.onclick = () => navigateChatSearch(1, renderMessages);
  const btnSearchStar = document.getElementById("btnChatSearchStarred");
  if (btnSearchStar) {
    btnSearchStar.onclick = () => {
      state.chatSearchStarredOnly = !state.chatSearchStarredOnly;
      syncStarFilterButton();
      runChatSearch(chatSearchInput?.value || "", renderMessages);
    };
  }
  const btnSearchClose = document.getElementById("btnChatSearchClose");
  if (btnSearchClose) btnSearchClose.onclick = () => closeChatSearch();

  // Pinned Messages Bar jump handler
  const pinnedBar = document.getElementById("pinnedMessagesBar");
  if (pinnedBar) {
    pinnedBar.onclick = (e) => {
      const chip = e.target.closest("[data-jump-mid]");
      if (chip) {
        jumpToMessageById(chip.getAttribute("data-jump-mid"), renderMessages);
      }
    };
  }

  // Message Queue Bar remove handler
  const queueBar = document.getElementById("messageQueueBar");
  if (queueBar) {
    queueBar.onclick = (e) => {
      const del = e.target.closest("[data-remove-qid]");
      if (del && state.activeThread) {
        removeQueuedMessage(state.activeThread.id, del.getAttribute("data-remove-qid"));
      }
    };
  }

  // Compact Button & Provider/Model Selection Modal
  const compactBtn = document.getElementById("btnCompactThread");
  if (compactBtn) {
    compactBtn.onclick = () => openCompactModal("");
  }
  const btnCloseCompact = document.getElementById("btnCloseCompactModal");
  const btnCancelCompact = document.getElementById("btnCancelCompactModal");
  const btnConfirmCompact = document.getElementById("btnConfirmCompact");
  if (btnCloseCompact) btnCloseCompact.onclick = () => closeCompactModal();
  if (btnCancelCompact) btnCancelCompact.onclick = () => closeCompactModal();
  document.querySelectorAll("#compactProviderGroup .compact-prov-btn").forEach((b) => {
    b.onclick = () => setCompactModalProvider(b.dataset.compactProv);
  });
  if (btnConfirmCompact) {
    btnConfirmCompact.onclick = async () => {
      const sel = getCompactModalSelection();
      closeCompactModal();
      await runCompact(sel.focusNote, sel.useAi, sel.provider, sel.model);
    };
  }

  // Summary Modal
  document.getElementById("btnSummaryModal").onclick = async () => {
    const thread = await ensureActiveThread();
    document.getElementById("summaryTextarea").value = thread.rolling_summary || "";
    document.getElementById("summaryModal").classList.remove("hidden");
  };
  document.getElementById("btnCloseSummary").onclick = () =>
    document.getElementById("summaryModal").classList.add("hidden");
  document.getElementById("btnGenerateLocalSummary").onclick = async () => {
    if (!state.activeThread) return;
    const data = await apiFetch(`/api/threads/${state.activeThread.id}/summarize`, {
      method: "POST",
      body: { use_ai: false },
    });
    state.activeThread = data.thread;
    document.getElementById("summaryTextarea").value = data.summary || "";
  };
  document.getElementById("btnGenerateAiSummary").onclick = async (e) => {
    if (!state.activeThread) return;
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Özetleniyor...";
    try {
      const data = await apiFetch(`/api/threads/${state.activeThread.id}/summarize`, {
        method: "POST",
        body: { use_ai: true, provider: state.selectedProvider },
      });
      state.activeThread = data.thread;
      document.getElementById("summaryTextarea").value = data.summary || "";
    } finally {
      btn.disabled = false;
      btn.textContent = "✨ Seçili AI ile Özetle";
    }
  };
  document.getElementById("btnSaveSummary").onclick = async () => {
    if (!state.activeThread) return;
    const val = document.getElementById("summaryTextarea").value.trim() || null;
    const data = await apiFetch(`/api/threads/${state.activeThread.id}`, {
      method: "PATCH",
      body: { rolling_summary: val },
    });
    state.activeThread = data.thread;
    document.getElementById("summaryModal").classList.add("hidden");
  };

  bindAutopilotEvents();
  bindChatMinimapEvents();
  bindMemoryEvents();
  bindRemoteAndMobileEvents();
  bindUsageEvents();
  bindPowerFeatureEvents();

  // Refresh Git Worktree status bar whenever Diff Drawer is toggled open
  const diffToggle = document.getElementById("btnToggleDiff");
  if (diffToggle) {
    diffToggle.addEventListener("click", () => {
      setTimeout(() => {
        const d = document.getElementById("diffDrawer");
        if (d && !d.classList.contains("hidden") && state.activeThread) {
          loadWorktreeStatus(state.activeThread.id, {
            refreshDiff,
            onThreadUpdated: (t) => {
              upsertThreadInList(t);
              renderTopbar();
              renderSidebarList();
            },
          });
        }
      }, 60);
    });
  }
}
