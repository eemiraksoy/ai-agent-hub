import { getModelDisplayLabel, stripModelParen, syncModelAndEffortForProvider } from "./api.js";
import {
  buildMultiSynthesisBarHtml,
  findMultiReplyGroupEndingAt,
  renderMessageQueueBar,
  renderPinnedMessagesBar,
} from "./chat_tools.js";
import { startNewChatFlow, startNewProjectFlow } from "./composer.js";
import { renderMarkdown, renderMermaidDiagrams } from "./markdown.js";
import { renderChatMinimap } from "./minimap.js";
import { isMultiSplitEnabled } from "./power_features.js";
import {
  EFFORT_LABELS,
  STRATEGY_LABELS,
  escapeHtml,
  formatDurationTr,
  formatTime,
  getProviderMeta,
  state,
} from "./state.js";

export function renderComposerState() {
  const mode = state.selectedMode;
  const isAgent = mode === "agent";

  document.getElementById("provBtnGemini").textContent = isAgent ? "⚡ Gemini" : "✦ Gemini";
  document.getElementById("provBtnClaude").textContent = isAgent ? "⚡ Claude" : "◈ Claude";
  document.getElementById("provBtnCodex").textContent = isAgent ? "⚡ Codex" : "◉ GPT";

  document.querySelectorAll(".provider-btn").forEach((btn) => {
    const p = btn.getAttribute("data-provider");
    btn.classList.toggle("active", p === state.selectedProvider);
  });

  // Populate Model Select
  const modelSel = document.getElementById("modelSelect");
  const effortSel = document.getElementById("effortSelect");
  const cat = state.catalogs[state.selectedProvider];

  if (cat && cat.models && cat.models.length) {
    if (!cat.models.some((m) => m.id === state.selectedModel)) {
      syncModelAndEffortForProvider(state.selectedProvider);
    }
    modelSel.innerHTML = cat.models
      .map(
        (m) =>
          `<option value="${escapeHtml(m.id)}" ${
            m.id === state.selectedModel ? "selected" : ""
          }>${escapeHtml(stripModelParen(m.label))}</option>`
      )
      .join("");
    modelSel.classList.remove("hidden");

    const activeModelObj =
      cat.models.find((m) => m.id === state.selectedModel) || cat.models[0];
    const efforts = activeModelObj.efforts || [];
    if (efforts.length) {
      if (!efforts.includes(state.selectedEffort)) {
        state.selectedEffort = activeModelObj.default_effort || efforts[0];
      }
      effortSel.innerHTML = efforts
        .map(
          (ef) =>
            `<option value="${escapeHtml(ef)}" ${
              ef === state.selectedEffort ? "selected" : ""
            }>${escapeHtml(EFFORT_LABELS[ef] || ef)}</option>`
        )
        .join("");
      effortSel.classList.remove("hidden");
    } else {
      effortSel.innerHTML = "";
      effortSel.classList.add("hidden");
    }
  } else {
    modelSel.classList.add("hidden");
    effortSel.classList.add("hidden");
  }

  document.getElementById("handoffSelect").value = state.selectedStrategy;
  const approvalWrap = document.querySelector(".approval-menu-wrap");
  if (approvalWrap) {
    approvalWrap.classList.remove("hidden");
  }
  document.getElementById("promptInput").placeholder =
    mode === "agent"
      ? `${getProviderMeta(state.selectedProvider, "agent").label}'a görev verin (dosya, kod, terminal, mail/otomasyon)...`
      : `${getProviderMeta(state.selectedProvider, "chat").label} ile sohbet edin veya ders/konu sorun (geniş anlatım modu)...`;

  updateSwitchNotice();
}

export function updateSwitchNotice() {
  const noticeEl = document.getElementById("switchNotice");
  const lastAssistant = [...state.messages]
    .reverse()
    .find((m) => m.role === "assistant" && m.provider);
  if (!lastAssistant) {
    noticeEl.classList.add("hidden");
    return;
  }
  const prev = lastAssistant.provider;
  const curr = state.selectedProvider;
  const prevLabel = getProviderMeta(prev, state.selectedMode).label;
  const currLabel = getProviderMeta(curr, state.selectedMode).label;
  const modelLabel = getModelDisplayLabel(curr, state.selectedModel);
  const effortLabel = state.selectedEffort
    ? (EFFORT_LABELS[state.selectedEffort] || state.selectedEffort).replace("🧠 ", "")
    : "";

  if (prev !== curr) {
    noticeEl.textContent = `🔄 Model Geçişi: ${prevLabel} → ${currLabel} (${modelLabel}${effortLabel ? " • " + effortLabel : ""})`;
    noticeEl.classList.remove("hidden");
  } else {
    noticeEl.classList.add("hidden");
  }
}

export function updateRunningUi() {
  const isRunning = Boolean(
    state.activeThread && state.activeThreadIds.has(state.activeThread.id)
  );
  const sendBtn = document.getElementById("btnSend");
  const stopBtn = document.getElementById("btnStop");
  if (sendBtn) {
    sendBtn.classList.remove("hidden");
    sendBtn.classList.toggle("queue-mode", isRunning);
    if (isRunning) {
      sendBtn.textContent = "+ Kuyruk";
      sendBtn.title = "AI çalışırken sıradaki mesajınızı kuyruğa ekleyin; mevcut yanıt bitince otomatik gönderilir";
    } else if (state.autopilotPlanning) {
      sendBtn.textContent = "⏳";
      sendBtn.title = "Otopilot planı hazırlanıyor...";
    } else if (state.autopilotMode) {
      sendBtn.textContent = "🗺️ Planla";
      sendBtn.title = "Otopilot planı oluştur";
    } else if (state.scheduleMode) {
      sendBtn.textContent = "⏰";
      sendBtn.title = "Mesajı seçilen saatte otomatik gönder";
    } else if (state.multiSendMode && state.multiSendProviders.length >= 2) {
      sendBtn.textContent = `🔀 ${state.multiSendProviders.length}`;
      sendBtn.title = "Seçilen AI'lara aynı anda gönder";
    } else {
      sendBtn.textContent = "↑";
      sendBtn.title = "Mesajı gönder (Enter)";
    }
  }
  if (stopBtn) {
    stopBtn.classList.toggle("hidden", !isRunning);
  }
  renderMessageQueueBar();
}

export function renderMessages(scrollToBottom = false) {
  const inner = document.getElementById("messagesInner");
  if (!state.messages.length) {
    const isAgent = state.selectedMode === "agent";
    inner.innerHTML = `
      <div class="welcome-box">
        <h2 class="welcome-title">${
          isAgent
            ? `⚡ ${escapeHtml(state.selectedProjectName || "Agent Çalışma Alanı")}`
            : "Bugün ne üzerinde çalışıyoruz?"
        }</h2>
        <p class="welcome-sub">${
          isAgent
            ? "Dosya okuma/yazma, terminal ve canlı Diff yetkili Agent modundasınız. İstediğiniz AI'a görev verin."
            : "Gemini, Claude ve ChatGPT aynı sohbette — istediğiniz an model değiştirin, + menüsünden Otopilot veya Çoklu Gönder açın."
        }</p>
        <div class="welcome-pills">
          <button type="button" class="welcome-pill-btn" id="cardQuickChat">💬 Sohbet</button>
          <button type="button" class="welcome-pill-btn" id="cardQuickAgent">⚡ Proje Agent</button>
          <button type="button" class="welcome-pill-btn" id="pillQuickAutopilot">🗺️ Planla ve Yürüt</button>
          <button type="button" class="welcome-pill-btn" id="pillQuickMulti">🔀 Çoklu Gönder</button>
        </div>
      </div>
    `;
    const cChat = document.getElementById("cardQuickChat");
    const cAgent = document.getElementById("cardQuickAgent");
    const pAp = document.getElementById("pillQuickAutopilot");
    const pMu = document.getElementById("pillQuickMulti");
    if (cChat) cChat.onclick = () => startNewChatFlow();
    if (cAgent) cAgent.onclick = () => startNewProjectFlow();
    if (pAp) pAp.onclick = () => document.getElementById("btnToggleAutopilot")?.click();
    if (pMu) pMu.onclick = () => document.getElementById("btnToggleMultiSend")?.click();
    renderPinnedMessagesBar();
    renderMessageQueueBar();
    updateRunningUi();
    renderChatMinimap();
    return;
  }

  state._suppressScrollLoadUntil = Date.now() + 450;

  const isThreadRunning =
    state.activeThread && state.activeThreadIds.has(state.activeThread.id);
  const lastId = state.messages[state.messages.length - 1]?.id;
  // Find index of the last user message so Multi-Send shows streaming state on ALL concurrent assistant replies
  let lastUserIdx = -1;
  for (let idx = state.messages.length - 1; idx >= 0; idx--) {
    if (state.messages[idx].role === "user") {
      lastUserIdx = idx;
      break;
    }
  }

  const limit = Math.max(15, state.visibleMessageCount || 15);
  const startIdx = Math.max(0, state.messages.length - limit);
  const visibleMsgs = state.messages.slice(startIdx);
  const splitEnabled = isMultiSplitEnabled();

  // Build HTML with optional Side-by-Side Split-Pane grouping for Multi-Send replies
  const chunks = [];
  let vi = 0;
  while (vi < visibleMsgs.length) {
    const msg = visibleMsgs[vi];
    const globalIdx = startIdx + vi;

    // Detect a Multi-Send group of 2-3 consecutive assistant replies from distinct providers
    if (msg.role === "assistant") {
      let endVi = vi;
      const seenProvs = new Set([msg.provider || ""]);
      while (endVi + 1 < visibleMsgs.length) {
        const nxt = visibleMsgs[endVi + 1];
        if (nxt.role !== "assistant" || !nxt.provider || seenProvs.has(nxt.provider)) break;
        seenProvs.add(nxt.provider);
        endVi++;
      }
      const groupLen = endVi - vi + 1;
      if (groupLen >= 2) {
        const endGlobal = startIdx + endVi;
        const multiGroup = !isThreadRunning
          ? findMultiReplyGroupEndingAt(state.messages, endGlobal)
          : null;
        const cardsHtml = [];
        for (let k = vi; k <= endVi; k++) {
          const gm = visibleMsgs[k];
          const gIdx = startIdx + k;
          const isStreamingItem =
            isThreadRunning &&
            (gm.id === lastId || (lastUserIdx >= 0 && gIdx > lastUserIdx));
          cardsHtml.push(
            `<div class="multi-split-col">${renderSingleMessageHtml(gm, isStreamingItem, null)}</div>`
          );
        }
        const synthHtml = multiGroup ? buildMultiSynthesisBarHtml(multiGroup) : "";
        const toggleLbl = splitEnabled ? "☰ Alt Alta" : "🪟 Yan Yana";
        chunks.push(
          `<div class="multi-split-wrap">` +
            `<div class="multi-split-head">` +
              `<span>🔀 Çoklu Karşılaştırma (${groupLen} AI)</span>` +
              `<button type="button" class="msg-act-btn" data-toggle-multi-split title="Yan yana / alt alta görünümü değiştir">${toggleLbl}</button>` +
            `</div>` +
            `<div class="${splitEnabled ? `multi-split-grid cols-${Math.min(3, groupLen)}` : "multi-stack-grid"}">${cardsHtml.join("")}</div>` +
            `${synthHtml}` +
          `</div>`
        );
        vi = endVi + 1;
        continue;
      }
    }

    const isStreamingThis =
      isThreadRunning &&
      msg.role === "assistant" &&
      (msg.id === lastId || (lastUserIdx >= 0 && globalIdx > lastUserIdx));
    const multiGroup =
      !isStreamingThis && !isThreadRunning
        ? findMultiReplyGroupEndingAt(state.messages, globalIdx)
        : null;
    chunks.push(renderSingleMessageHtml(msg, isStreamingThis, multiGroup));
    vi++;
  }
  inner.innerHTML = chunks.join("");

  renderPinnedMessagesBar();
  renderMessageQueueBar();
  updateContextTokenCounter();
  renderOverviewPanel();
  renderMermaidDiagrams();
  renderChatMinimap();

  if (scrollToBottom) {
    const sc = document.getElementById("messagesScroll");
    if (sc) {
      sc.scrollTop = sc.scrollHeight;
      state._lastMsgScrollTop = sc.scrollTop;
      requestAnimationFrame(() => {
        sc.scrollTop = sc.scrollHeight;
        state._lastMsgScrollTop = sc.scrollTop;
      });
    }
  }
}

export function loadOlderMessagesOnScroll() {
  if (state._loadingOlderMessages) return;
  const total = state.messages.length;
  const currentVisible = Math.max(15, state.visibleMessageCount || 15);
  if (currentVisible >= total) return;

  const sc = document.getElementById("messagesScroll");
  const inner = document.getElementById("messagesInner");
  if (!sc || !inner) return;

  state._loadingOlderMessages = true;
  const oldEnd = total - currentVisible;
  const batchSize = 20;
  const newStart = Math.max(0, oldEnd - batchSize);
  const olderChunk = state.messages.slice(newStart, oldEnd);

  if (olderChunk.length) {
    const prevHeight = sc.scrollHeight;
    const prevTop = sc.scrollTop;
    const chunkHtml = olderChunk.map((m) => renderSingleMessageHtml(m, false)).join("");
    inner.insertAdjacentHTML("afterbegin", chunkHtml);
    state.visibleMessageCount = total - newStart;
    // Preserve exact viewport position with zero visual jump
    sc.scrollTop = sc.scrollHeight - prevHeight + prevTop;
    renderMermaidDiagrams();
  }
  state._loadingOlderMessages = false;
}

export function renderOverviewPanel() {
  const drawer = document.getElementById("overviewDrawer");
  const body = document.getElementById("overviewBody");
  const toggleBtn = document.getElementById("btnToggleOverview");
  if (!drawer || !body) return;

  drawer.classList.toggle("hidden", !state.overviewOpen);
  if (toggleBtn) {
    toggleBtn.classList.toggle("btn-primary", state.overviewOpen);
  }
  if (!state.overviewOpen) return;

  const msgs = state.messages || [];

  // 1. Collect Uploads (newest first)
  const uploads = [];
  const seenUploadIds = new Set();
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i];
    for (const a of m.attachments || []) {
      const key = a.id || a.path || a.name;
      if (key && !seenUploadIds.has(key)) {
        seenUploadIds.add(key);
        uploads.push({ ...a, _msgId: m.id });
      }
    }
  }

  // 2. Collect Generated Files / Artifacts (file:/// links in assistant messages + modified_files)
  const artifacts = [];
  const seenArt = new Set();
  const fileLinkRe = /\[([^\]]+)\]\(file:\/\/\/([^)\s]+)\)/g;
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i];
    if (m.role === "assistant" && m.content) {
      let match;
      while ((match = fileLinkRe.exec(m.content)) !== null) {
        const label = match[1].trim();
        let fpath = decodeURIComponent(match[2].trim()).replace(/\//g, "\\");
        if (!seenArt.has(fpath.toLowerCase())) {
          seenArt.add(fpath.toLowerCase());
          artifacts.push({ label, path: fpath, icon: label.toLowerCase().endsWith(".pdf") ? "📕" : "📄" });
        }
      }
    }
    for (const mf of m.modified_files || []) {
      const key = String(mf).toLowerCase();
      if (!seenArt.has(key)) {
        seenArt.add(key);
        artifacts.push({ label: String(mf).split(/[\\/]/).pop(), path: String(mf), icon: "📝" });
      }
    }
  }

  // 3. Collect Agent Steps / Background Tasks
  const steps = [];
  for (const m of msgs) {
    for (const t of m.tool_events || []) {
      steps.push({ name: t.name || "işlem", summary: t.summary || "", msgId: m.id });
    }
  }

  const pluginNames = { raw: "Ham Dosya", markitdown: "MarkItDown", docling: "Docling" };
  const activePluginLabel = pluginNames[state.activePlugin] || "Ham Dosya";
  const tokText = document.getElementById("contextTokenBadge")?.textContent || "~0 token";

  const visibleSteps = state.overviewShowAllSteps ? steps.slice().reverse() : steps.slice(-4).reverse();
  const stepsHtml = visibleSteps.length
    ? visibleSteps
        .map(
          (s) =>
            `<button type="button" class="overview-row" data-ov-jump="${escapeHtml(s.msgId)}" title="${escapeHtml(s.summary || s.name)}">` +
            `<span class="overview-row-icon">⚙</span>` +
            `<span class="overview-row-text">${escapeHtml(s.name)}${s.summary ? " — " + escapeHtml(s.summary) : ""}</span>` +
            `</button>`
        )
        .join("") +
      (steps.length > 4
        ? `<button type="button" class="overview-see-all" data-ov-toggle="steps">${
            state.overviewShowAllSteps ? "Daha az göster" : `Tümünü gör (${steps.length})`
          }</button>`
        : "")
    : `<div class="overview-empty">Bu sohbette henüz agent işlemi yok.</div>`;

  const artifactsHtml = artifacts.length
    ? artifacts
        .slice(0, 12)
        .map(
          (a) =>
            `<button type="button" class="overview-row" data-ov-reveal="${escapeHtml(a.path)}" title="Klasörde göster: ${escapeHtml(a.path)}">` +
            `<span class="overview-row-icon">${a.icon}</span>` +
            `<span class="overview-row-text">${escapeHtml(a.label)}</span>` +
            `<span class="overview-row-meta">📂</span>` +
            `</button>`
        )
        .join("")
    : `<div class="overview-empty">Oluşturulan dosya veya not yok.</div>`;

  const visibleUploads = state.overviewShowAllUploads ? uploads : uploads.slice(0, 5);
  const uploadsHtml = visibleUploads.length
    ? visibleUploads
        .map((u) => {
          const icon = u.kind === "image" ? "🖼️" : u.converted ? "⚡" : "📎";
          const actionAttr =
            u.converted && u.id
              ? `data-ov-preview="${escapeHtml(u.id)}"`
              : u.path
              ? `data-ov-reveal="${escapeHtml(u.path)}"`
              : "";
          return (
            `<button type="button" class="overview-row" ${actionAttr} title="${escapeHtml(u.name || "dosya")}">` +
            `<span class="overview-row-icon">${icon}</span>` +
            `<span class="overview-row-text">${escapeHtml(u.name || "dosya")}</span>` +
            `</button>`
          );
        })
        .join("") +
      (uploads.length > 5
        ? `<button type="button" class="overview-see-all" data-ov-toggle="uploads">${
            state.overviewShowAllUploads ? "Daha az göster" : `Tümünü gör (${uploads.length})`
          }</button>`
        : "")
    : `<div class="overview-empty">Bu sohbete dosya yüklenmedi.</div>`;

  body.innerHTML = `
    <div class="overview-section first">
      <button type="button" class="overview-row" data-ov-action="files">
        <span class="overview-row-icon">📄</span>
        <span class="overview-row-text">Dosyalar</span>
        <span class="overview-row-meta">${artifacts.length || ""}</span>
      </button>
      <button type="button" class="overview-row" data-ov-action="plugins">
        <span class="overview-row-icon">🧩</span>
        <span class="overview-row-text">Eklentiler</span>
        <span class="overview-row-meta">${escapeHtml(activePluginLabel)} ›</span>
      </button>
      <button type="button" class="overview-row" data-ov-action="summary">
        <span class="overview-row-icon">🧠</span>
        <span class="overview-row-text">Bağlam &amp; Özet</span>
        <span class="overview-row-meta">${escapeHtml(tokText)}</span>
      </button>
    </div>

    <div class="overview-section">
      <div class="overview-section-title">
        <span>Agent İşlemleri</span>
        <span class="overview-count-pill">${steps.length}</span>
      </div>
      ${stepsHtml}
    </div>

    <div class="overview-section">
      <div class="overview-section-title">
        <span>Oluşturulan Dosyalar</span>
        <span class="overview-count-pill">${artifacts.length}</span>
      </div>
      ${artifactsHtml}
    </div>

    <div class="overview-section">
      <div class="overview-section-title">
        <span>Yüklenenler</span>
        <span class="overview-count-pill">${uploads.length}</span>
      </div>
      ${uploadsHtml}
    </div>
  `;
}

export function updateContextTokenCounter() {
  const badge = document.getElementById("contextTokenBadge");
  const suggestBar = document.getElementById("compactSuggestBar");
  const suggestText = document.getElementById("compactSuggestText");
  if (!badge) return;

  const anchor = Number(state.activeThread?.compacted_after_seq || 0);
  const activeMsgs = (state.messages || []).filter(
    (m) => (m.role === "user" || m.role === "assistant") && Number(m.seq || 0) > anchor
  );
  let chars = activeMsgs.reduce((acc, m) => acc + (m.content ? m.content.length : 0), 0);
  if (anchor > 0 && state.activeThread?.rolling_summary) {
    chars += state.activeThread.rolling_summary.length;
  }
  const estTokens = chars ? Math.max(1, Math.round(chars / 3.8)) : 0;
  const label = estTokens >= 1000 ? `~${(estTokens / 1000).toFixed(1)}K` : `~${estTokens}`;
  badge.textContent = label;
  badge.title = `Tahmini aktif bağlam: ${label} token`;
  const threshold = Number(state.compactThreshold || 0);
  const isHeavy = threshold > 0 && estTokens >= threshold;
  badge.classList.toggle("warn", isHeavy);

  if (suggestBar) {
    if (isHeavy && state.activeThread) {
      if (suggestText) {
        suggestText.textContent = `💡 Bağlam büyüdü (${label} / ${Math.round(threshold / 1000)}K eşik) — token tasarrufu için sıkıştırabilirsiniz.`;
      }
      suggestBar.classList.remove("hidden");
    } else {
      suggestBar.classList.add("hidden");
    }
  }
}

export function renderSingleMessageHtml(msg, isStreaming, multiGroup = null) {
  if (msg.role === "system") {
    const meta = msg.handoff_meta || {};
    if (meta.type === "compact") {
      const savedPill =
        typeof meta.saved_pct === "number"
          ? `<span class="compact-save-pill">-%${meta.saved_pct} token</span>`
          : "";
      const tokText =
        meta.before_tokens && meta.after_tokens
          ? `~${meta.before_tokens} → ~${meta.after_tokens} token`
          : "";
      const focusTag = meta.focus_note
        ? `<div style="font-size:11.5px;color:#cbd5e1;margin-top:4px;">🎯 Odak: ${escapeHtml(meta.focus_note)}</div>`
        : "";
      return `
        <div class="compact-divider-card" data-msgid="${escapeHtml(msg.id || "")}">
          <div class="compact-divider-head">
            <span>🗜️ <b>Bağlam Sıkıştırıldı (/compact)</b> • ${escapeHtml(meta.engine || "Özet")}</span>
            <span class="compact-divider-stats">
              <span>${meta.compacted_messages || 0} mesaj özetlendi</span>
              ${tokText ? `<span>${tokText}</span>` : ""}
              ${savedPill}
              <button class="btn btn-sm" data-uncompact="1" title="Sıkıştırmayı geri al (tüm eski mesajlar korunur)" style="padding:2px 8px;font-size:11px;">↩️ Geri Al</button>
            </span>
          </div>
          ${focusTag}
          ${
            meta.fallback_reason
              ? `<div class="compact-divider-focus" style="color:#fbbf24;">⚠️ AI sıkıştırma hatası: ${escapeHtml(meta.fallback_reason)}</div>`
              : ""
          }
          <details class="compact-divider-details">
            <summary>Sıkıştırılan bağlam özetini göster (sonraki mesajlarda AI'a sadece bu gider)</summary>
            <div class="compact-divider-body">${renderMarkdown(msg.content || "")}</div>
          </details>
        </div>
      `;
    }
    if (meta.type === "autopilot_summary") {
      return `
        <div class="compact-divider-card autopilot-summary-card" data-msgid="${escapeHtml(msg.id || "")}">
          <div class="compact-divider-body">${renderMarkdown(msg.content || "")}</div>
        </div>
      `;
    }
    return `
      <div class="compact-divider-card" data-msgid="${escapeHtml(msg.id || "")}">
        <div class="compact-divider-body">${renderMarkdown(msg.content || "")}</div>
      </div>
    `;
  }

  const isUser = msg.role === "user";
  const prov = msg.provider || "gemini";
  const meta = getProviderMeta(prov, state.selectedMode);

  let handoffBanner = "";
  if (!isUser && msg.handoff_meta && msg.handoff_meta.handoff_applied) {
    const hm = msg.handoff_meta;
    const fromL = getProviderMeta(hm.from_provider, state.selectedMode).label;
    const toL = getProviderMeta(hm.to_provider, state.selectedMode).label;
    const stratL = STRATEGY_LABELS[hm.strategy_used] || hm.strategy_used;
    handoffBanner = `
      <div class="handoff-banner">
        <span>🔄 <b>Bağlam Devredildi:</b> ${escapeHtml(fromL)} → ${escapeHtml(toL)} • ${escapeHtml(stratL)}</span>
        <span>${hm.delta_message_count} mesaj (~${hm.estimated_handoff_tokens} token)</span>
      </div>
    `;
  }

  const modelChip =
    !isUser && msg.model
      ? `<span class="mode-tag">${escapeHtml(getModelDisplayLabel(prov, msg.model))}${
          msg.reasoning_effort ? " • " + escapeHtml(msg.reasoning_effort) : ""
        }</span>`
      : "";

  const durationMs = !isUser ? msg.handoff_meta?.duration_ms : null;
  const durationLabel = durationMs != null ? formatDurationTr(durationMs) : "";
  const durationChip =
    !isUser && !isStreaming && durationLabel
      ? `<span class="mode-tag" style="color:var(--text-muted);font-weight:500;" title="Yanıt üretme süresi">⏱️ ${escapeHtml(durationLabel)}</span>`
      : "";

  const authorHtml = isUser
    ? `<span>Siz</span>`
    : `<span class="ai-pill ${escapeHtml(prov)}">${meta.icon} ${escapeHtml(meta.label)}</span>
       ${modelChip}
       ${durationChip}
       ${isStreaming ? '<span class="streaming-pulse" title="Yanıt üretiliyor..."></span>' : ""}`;

  const bodyHtml = msg.content
    ? renderMarkdown(msg.content)
    : isStreaming
    ? `<span style="color:var(--text-muted);font-style:italic;">${escapeHtml(meta.label)} düşünüyor...</span>`
    : "";

  const toolsHtml = buildAgentStepsHtml(msg, isStreaming);

  let filesHtml = "";
  if (msg.modified_files && msg.modified_files.length) {
    filesHtml = `<div class="files-strip">${msg.modified_files
      .map((f) => `<span class="file-tag">± ${escapeHtml(f)}</span>`)
      .join("")}</div>`;
  }

  let attHtml = "";
  if (msg.attachments && msg.attachments.length) {
    attHtml = `<div class="msg-attachments">${msg.attachments
      .map((a) => {
        if (a.converted && a.md_name) {
          const tok = a.estimated_tokens ? ` • ~${a.estimated_tokens} tok` : "";
          return `<span class="att-chip converted">⚡ <b>${escapeHtml(a.md_name)}</b> <span class="att-badge">${escapeHtml(a.converter || "md")}${tok}</span> <button class="att-action-btn preview-md-btn" data-uid="${escapeHtml(a.id)}" title="Markdown Önizle">👁</button></span>`;
        }
        if (a.kind === "image") {
          return `<span class="att-chip"><img class="att-thumb" src="/api/uploads/${escapeHtml(a.id)}/file" alt="" /><span>${escapeHtml(a.name)}</span></span>`;
        }
        return `<span class="att-chip">📎 <span>${escapeHtml(a.name)}</span></span>`;
      })
      .join("")}</div>`;
  }

  let actionsHtml = "";
  const isStarred = Boolean(msg.is_starred);
  const isPinned = Boolean(msg.is_pinned);
  if (!isStreaming && msg.id && !msg._optimistic) {
    const starBtn = `<button class="msg-act-btn ${isStarred ? "active-star" : ""}" data-star-mid="${escapeHtml(msg.id)}" title="${isStarred ? "Favorilerden çıkar" : "Favorilere ekle"}">${isStarred ? "⭐" : "☆"}</button>`;
    const pinBtn = `<button class="msg-act-btn ${isPinned ? "active-pin" : ""}" data-pin-mid="${escapeHtml(msg.id)}" title="${isPinned ? "Sabitlemeyi kaldır" : "Sohbetin üstüne sabitle"}">📌</button>`;
    const memBtn = `<button class="msg-act-btn" data-mem-mid="${escapeHtml(msg.id)}" title="Bu bilgiyi Ortak Hafızaya ekle (Gemini + Claude + ChatGPT)">🧠</button>`;
    const forkBtn = `<button class="msg-act-btn" data-fork-mid="${escapeHtml(msg.id)}" title="Bu mesajdan itibaren yeni bir sohbet dalı (Fork) aç">🌿</button>`;
    const cpInfo = !isUser && msg.handoff_meta?.checkpoint;
    const cpBtn =
      cpInfo && cpInfo.file_count > 0
        ? `<button class="msg-act-btn cp-restore-btn" data-restore-cp-mid="${escapeHtml(msg.id)}" title="Bu adımın değiştirdiği ${cpInfo.file_count} dosyayı önceki haline geri döndür">⏪ Geri Al (${cpInfo.file_count})</button>`
        : "";
    if (isUser) {
      actionsHtml = `
        <div class="msg-actions-bar">
          <button class="msg-act-btn" data-copy-mid="${escapeHtml(msg.id)}" title="Mesajı Kopyala">📋 Kopyala</button>
          ${forkBtn}
          ${memBtn}
          ${starBtn}
          ${pinBtn}
          <button class="msg-act-btn" data-del-mid="${escapeHtml(msg.id)}" title="Mesajı Sil">🗑 Sil</button>
        </div>
      `;
    } else {
      const otherProvs = ["gemini", "claude", "codex"].filter((p) => p !== prov);
      const retryItems = otherProvs
        .map((p) => {
          const pm = getProviderMeta(p, state.selectedMode);
          return `<button type="button" class="mini-ai-opt" data-retry-mid="${escapeHtml(msg.id)}" data-retry-prov="${p}">${pm.icon} ${escapeHtml(pm.label)} ile cevapla</button>`;
        })
        .join("");
      const verifyItems = otherProvs
        .map((p) => {
          const pm = getProviderMeta(p, state.selectedMode);
          return `<button type="button" class="mini-ai-opt" data-verify-mid="${escapeHtml(msg.id)}" data-verify-prov="${p}">🔍 ${escapeHtml(pm.label)} ile doğrula</button>`;
        })
        .join("");
      actionsHtml = `
        <div class="msg-actions-bar">
          <button class="msg-act-btn" data-copy-mid="${escapeHtml(msg.id)}" title="Markdown Olarak Kopyala">📋 Kopyala</button>
          <button class="msg-act-btn" data-regen-mid="${escapeHtml(msg.id)}" title="Aynı modelle yeniden üret">↻ Yeniden Üret</button>
          <span class="mini-ai-menu-wrap">
            <button type="button" class="msg-act-btn cross-check-btn" data-other-ai-trigger="${escapeHtml(msg.id)}" title="Başka AI ile yeniden cevapla veya bu cevabı doğrulat">🔀 Başka AI ▾</button>
            <div class="mini-ai-popover hidden" data-other-ai-popover="${escapeHtml(msg.id)}">
              <div class="mini-ai-popover-title">Yeniden Cevapla</div>
              ${retryItems}
              <div class="mini-ai-popover-sep"></div>
              <div class="mini-ai-popover-title">Bu Cevabı Doğrula</div>
              ${verifyItems}
            </div>
          </span>
          ${cpBtn}
          ${forkBtn}
          ${memBtn}
          ${starBtn}
          ${pinBtn}
          <button class="msg-act-btn" data-del-mid="${escapeHtml(msg.id)}" title="Mesajı Sil">🗑 Sil</button>
        </div>
      `;
    }
  }
  const multiSynthHtml = multiGroup ? buildMultiSynthesisBarHtml(multiGroup) : "";

  const rawText = String(msg.content || "");
  const lineCount = rawText ? rawText.split("\n").length : 0;
  const isCollapsible =
    !isStreaming &&
    Boolean(msg.id) &&
    (isUser ? rawText.length > 260 || lineCount > 5 : rawText.length > 360 || lineCount > 6);
  const defaultCollapsed = isUser && (rawText.length > 420 || lineCount > 7);
  const isCollapsed =
    isCollapsible &&
    (state.collapsedMsgIds.has(msg.id) ||
      (defaultCollapsed && !state.expandedMsgIds.has(msg.id)));

  const headerCollapseBtn = isCollapsible
    ? `<button class="msg-collapse-chip" data-toggle-collapse-mid="${escapeHtml(msg.id)}" title="${
        isCollapsed ? "Mesajı aşağıya doğru aç" : "Mesajı daralt"
      }">${isCollapsed ? "▾ Aç" : "▴ Daralt"}</button>`
    : "";

  const footerExpandBtn = isCollapsed
    ? `<button class="msg-expand-bar" data-toggle-collapse-mid="${escapeHtml(msg.id)}">▾ Tamamını Göster (${lineCount} satır)</button>`
    : "";

  // Subtle Shared Memory / Cross-Thread Recall pills (only shown when actually used!)
  let memoryPillsHtml = "";
  if (!isUser && !isStreaming && msg.handoff_meta) {
    const refList = msg.handoff_meta.referenced_threads || [];
    const recList = msg.handoff_meta.auto_recalled_threads || [];
    const savedList = msg.handoff_meta.saved_memories || [];
    const pills = [];
    if (refList.length) {
      pills.push(
        `<span class="msg-memory-pill ref">🔗 Referans: ${refList.map((r) => "@" + escapeHtml(r.title)).join(", ")}</span>`
      );
    }
    if (recList.length) {
      pills.push(
        `<span class="msg-memory-pill recall">💭 Geçmişten hatırlandı: ${recList.map((r) => escapeHtml(r.title)).join(", ")}</span>`
      );
    }
    if (savedList.length) {
      const preview = savedList.map((s) => escapeHtml(s.content)).join(" • ");
      pills.push(
        `<button type="button" class="msg-memory-pill saved" data-open-memory-pill title="Ortak Hafıza Yöneticisini Aç">🧠 Ortak hafızaya kaydedildi: ${preview}</button>`
      );
    }
    if (pills.length) {
      memoryPillsHtml = `<div class="msg-memory-pills-row">${pills.join("")}</div>`;
    }
  }

  return `
    ${handoffBanner}
    <article class="msg-card ${isUser ? "user" : `assistant ${escapeHtml(prov)}`}" data-msgid="${escapeHtml(msg.id || "")}">
      <div class="msg-header">
        <div class="msg-author">${authorHtml}</div>
        <div class="msg-header-right">
          ${headerCollapseBtn}
          <span>${formatTime(msg.created_at)}</span>
        </div>
      </div>
      ${attHtml}
      <div class="msg-content ${isCollapsed ? "is-collapsed" : ""}">${bodyHtml}</div>
      ${footerExpandBtn}
      ${toolsHtml}
      ${filesHtml}
      ${memoryPillsHtml}
      ${actionsHtml}
    </article>
    ${multiSynthHtml}
  `;
}

export function buildAgentStepsHtml(msg, isStreaming) {
  if (!msg.tool_events || !msg.tool_events.length) return "";
  const toolLabelMap = {
    read_file: "Dosya okunuyor",
    read: "Dosya okunuyor",
    write_file: "Dosya yazılıyor",
    write: "Dosya yazılıyor",
    edit_file: "Dosya düzenleniyor",
    edit: "Dosya düzenleniyor",
    replace_file_content: "Dosya güncelleniyor",
    multi_replace_file_content: "Dosya güncelleniyor",
    run_command: "Komut çalıştırılıyor",
    bash: "Terminal komutu",
    command_execution: "Komut çalıştırılıyor",
    commandexecution: "Komut çalıştırılıyor",
    file_change: "Dosya değiştirildi",
    filechange: "Dosya değiştirildi",
    grep_search: "Kodda arama yapılıyor",
    grep: "Kodda arama yapılıyor",
    find_by_name: "Dosya aranıyor",
    glob: "Dosyalar taranıyor",
    list_dir: "Klasör inceleniyor",
    search_web: "Web araması yapılıyor",
    web_search: "Web araması yapılıyor",
    websearch: "Web araması yapılıyor",
    agent_thought: "🧠 Düşünülüyor",
    thinking: "🧠 Düşünülüyor",
    tool_call: "Araç çalıştırılıyor",
  };
  const rows = msg.tool_events
    .map((t, idx) => {
      const rawName = String(t.name || "işlem");
      const niceLabel = toolLabelMap[rawName.toLowerCase()] || rawName;
      const explicitDone = t.status === "completed" || t.status === "failed";
      const isLastActive = isStreaming && (t.status === "running" || (!explicitDone && idx === msg.tool_events.length - 1));
      const badge = isLastActive ? "⏳" : `${idx + 1}.`;
      const summary = t.summary ? `<span class="agent-step-summary">${escapeHtml(t.summary)}</span>` : "";
      return `<div class="agent-step-item ${isLastActive ? "active" : ""}"><span class="agent-step-num">${badge}</span><span class="agent-step-label">${escapeHtml(niceLabel)}</span>${summary}</div>`;
    })
    .join("");
  const shouldOpen = isStreaming || msg.tool_events.length <= 6;
  const headText = isStreaming
    ? `⚡ Çalışıyor — ${msg.tool_events.length}. adım işleniyor...`
    : `⚡ ${msg.tool_events.length} adım sırayla tamamlandı`;
  return `
    <details class="agent-steps-box" ${shouldOpen ? "open" : ""}>
      <summary>${headText}</summary>
      <div class="agent-steps-list">${rows}</div>
    </details>
  `;
}

export function scheduleStreamingMessageDom(msg) {
  if (!state._streamPendingMsgs) state._streamPendingMsgs = new Map();
  if (msg && msg.id) state._streamPendingMsgs.set(msg.id, msg);
  if (state._streamRenderTimer) return;
  state._streamRenderTimer = setTimeout(() => {
    state._streamRenderTimer = null;
    const pending = state._streamPendingMsgs ? Array.from(state._streamPendingMsgs.values()) : [];
    if (state._streamPendingMsgs) state._streamPendingMsgs.clear();
    for (const target of pending) {
      updateStreamingMessageDom(target);
    }
  }, 75);
}

export function updateStreamingMessageDom(msg) {
  const card = document.querySelector(`.msg-card[data-msgid="${CSS.escape(msg.id)}"] .msg-content`);
  if (card) {
    card.innerHTML = renderMarkdown(msg.content);
    const sc = document.getElementById("messagesScroll");
    const nearBottom = sc.scrollHeight - sc.scrollTop - sc.clientHeight < 180;
    if (nearBottom) sc.scrollTop = sc.scrollHeight;
  } else {
    renderMessages(true);
  }
}

export function updateStreamingToolsDom(msg) {
  const article = document.querySelector(`.msg-card[data-msgid="${CSS.escape(msg.id)}"]`);
  if (!article) return;
  const html = buildAgentStepsHtml(msg, true);
  const existing = article.querySelector(".agent-steps-box");
  if (existing) {
    existing.outerHTML = html;
  } else {
    const contentEl = article.querySelector(".msg-content");
    if (contentEl) contentEl.insertAdjacentHTML("afterend", html);
  }
  const sc = document.getElementById("messagesScroll");
  if (sc && sc.scrollHeight - sc.scrollTop - sc.clientHeight < 200) {
    sc.scrollTop = sc.scrollHeight;
  }
}
