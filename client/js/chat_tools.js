import { apiFetch } from "./api.js";
import { scrollMessageCardIntoView } from "./minimap.js";
import { escapeHtml, getProviderMeta, state } from "./state.js";

// ------------------------------------------------------------------
// 1. Mesaj Kuyruğu (Message Queue while AI is running)
// ------------------------------------------------------------------
export function getThreadQueue(threadId) {
  if (!threadId) return [];
  if (!state.messageQueueByThread[threadId]) {
    state.messageQueueByThread[threadId] = [];
  }
  return state.messageQueueByThread[threadId];
}

export function enqueueMessageForThread(threadId, item) {
  if (!threadId || !item) return;
  const q = getThreadQueue(threadId);
  q.push({
    id: `q-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    ...item,
  });
  renderMessageQueueBar();
}

export function removeQueuedMessage(threadId, queueId) {
  if (!threadId) return;
  const q = getThreadQueue(threadId);
  state.messageQueueByThread[threadId] = q.filter((x) => x.id !== queueId);
  renderMessageQueueBar();
}

export function renderMessageQueueBar() {
  const host = document.getElementById("messageQueueBar");
  if (!host) return;
  const tid = state.activeThread?.id;
  const q = tid ? getThreadQueue(tid) : [];
  if (!q.length) {
    host.classList.add("hidden");
    host.innerHTML = "";
    return;
  }
  host.classList.remove("hidden");
  host.innerHTML = `
    <div class="queue-bar-header">
      <span>⏳ <b>Mesaj Kuyruğu (${q.length})</b> — mevcut yanıt bitince sırayla otomatik gönderilecek</span>
    </div>
    <div class="queue-bar-list">
      ${q
        .map((item, idx) => {
          const meta = getProviderMeta(item.provider || state.selectedProvider, item.mode || state.selectedMode);
          const snippet = String(item.text || "").replace(/\s+/g, " ").trim();
          const preview = snippet.length > 90 ? snippet.slice(0, 90) + "…" : snippet || "Ekli dosyalar";
          const attBadge = item.attachments?.length ? ` <span class="mode-tag">📎 ${item.attachments.length}</span>` : "";
          return `
            <div class="queue-chip" data-qid="${escapeHtml(item.id)}">
              <span class="queue-idx">#${idx + 1}</span>
              <span class="ai-pill ${escapeHtml(item.provider || "gemini")}" style="padding:1px 6px;font-size:10.5px;">${meta.icon} ${escapeHtml(meta.label)}</span>
              <span class="queue-text">${escapeHtml(preview)}${attBadge}</span>
              <button type="button" class="queue-del-btn" data-remove-qid="${escapeHtml(item.id)}" title="Kuyruktan çıkar">✕</button>
            </div>
          `;
        })
        .join("")}
    </div>
  `;
}

export async function flushNextQueuedMessage(threadId, sendMessageFn) {
  if (!threadId) return;
  const q = getThreadQueue(threadId);
  if (!q.length) return;
  if (state.activeThreadIds.has(threadId)) return;

  const next = q.shift();
  renderMessageQueueBar();
  if (!next) return;

  // If user is currently viewing this thread, route through normal sendMessage for optimistic UI
  if (state.activeThread && state.activeThread.id === threadId && typeof sendMessageFn === "function") {
    state.selectedProvider = next.provider || state.selectedProvider;
    state.selectedModel = next.model ?? state.selectedModel;
    state.selectedEffort = next.effort ?? state.selectedEffort;
    await sendMessageFn(next.text, next.provider, {
      attachments: next.attachments || [],
      model: next.model,
      effort: next.effort,
      mode: next.mode,
      referenced_thread_ids: next.referenced_thread_ids || [],
    });
    return;
  }

  // Background thread: fire directly via API so queued work still runs seamlessly!
  try {
    await apiFetch(`/api/threads/${threadId}/messages`, {
      method: "POST",
      body: {
        content: next.text,
        provider: next.provider,
        model: next.model,
        reasoning_effort: next.effort,
        mode: next.mode || "chat",
        project_path: next.project_path || null,
        handoff_strategy: next.handoff_strategy || "auto",
        attachment_ids: (next.attachments || []).map((a) => a.id),
        approval_policy: next.approval_policy || state.approvalPolicy || "auto",
        referenced_thread_ids: next.referenced_thread_ids || [],
      },
    });
  } catch (err) {
    console.error("Queued message send failed:", err);
  }
}

// ------------------------------------------------------------------
// 2. Pinned Messages Bar & Star/Pin Toggle
// ------------------------------------------------------------------
export function renderPinnedMessagesBar() {
  const host = document.getElementById("pinnedMessagesBar");
  if (!host) return;
  const pinned = (state.messages || []).filter((m) => m.is_pinned);
  if (!pinned.length) {
    host.classList.add("hidden");
    host.innerHTML = "";
    return;
  }
  host.classList.remove("hidden");
  host.innerHTML = `
    <span class="pinned-bar-label">📌 Sabitlenenler (${pinned.length}):</span>
    <div class="pinned-bar-chips">
      ${pinned
        .map((m) => {
          const clean = String(m.content || "").replace(/[#*`>\n]+/g, " ").trim();
          const label = clean.length > 48 ? clean.slice(0, 48) + "…" : clean || "Mesaj";
          const who = m.role === "user" ? "Siz" : getProviderMeta(m.provider || "gemini", state.selectedMode).short;
          return `<button type="button" class="pinned-msg-chip" data-jump-mid="${escapeHtml(m.id)}" title="${escapeHtml(clean.slice(0, 200))}"><b>${escapeHtml(who)}:</b> ${escapeHtml(label)}</button>`;
        })
        .join("")}
    </div>
  `;
}

export async function toggleMessageFlag(messageId, flagName, renderMessagesFn) {
  if (!state.activeThread || !messageId) return;
  const msg = state.messages.find((m) => m.id === messageId);
  if (!msg) return;
  const nextVal = !Boolean(msg[flagName]);
  msg[flagName] = nextVal;
  renderPinnedMessagesBar();
  if (typeof renderMessagesFn === "function") renderMessagesFn(false);
  try {
    const res = await apiFetch(`/api/threads/${state.activeThread.id}/messages/${messageId}`, {
      method: "PATCH",
      body: { [flagName]: nextVal },
    });
    if (res?.message) {
      const idx = state.messages.findIndex((m) => m.id === messageId);
      if (idx >= 0) state.messages[idx] = res.message;
      renderPinnedMessagesBar();
    }
  } catch (err) {
    // Revert on error
    msg[flagName] = !nextVal;
    renderPinnedMessagesBar();
    if (typeof renderMessagesFn === "function") renderMessagesFn(false);
    alert(`Güncelleme hatası: ${err.message}`);
  }
}

export function jumpToMessageById(messageId, renderMessagesFn) {
  if (!messageId) return;
  const idx = state.messages.findIndex((m) => m.id === messageId);
  if (idx < 0) return;

  // Ensure older messages are loaded into DOM if the match is above the current window
  const needed = state.messages.length - idx + 2;
  if (needed > (state.visibleMessageCount || 15)) {
    state.visibleMessageCount = Math.min(state.messages.length, needed);
    if (typeof renderMessagesFn === "function") renderMessagesFn(false);
  }

  requestAnimationFrame(() => {
    const card = document.querySelector(`.msg-card[data-msgid="${CSS.escape(messageId)}"]`);
    if (card) {
      scrollMessageCardIntoView(card, "center");
      card.classList.remove("minimap-flash");
      void card.offsetWidth;
      card.classList.add("minimap-flash");
      setTimeout(() => card.classList.remove("minimap-flash"), 1400);
    }
  });
}

// ------------------------------------------------------------------
// 3. In-Chat Search (Ctrl+F) — Word-level <mark> highlight & scroll
// ------------------------------------------------------------------
const _SEARCH_SKIP_SELECTOR = "script, style, svg, .katex, .katex-mathml, button, input, textarea";

function _normSearch(s) {
  return String(s || "").toLocaleLowerCase("tr-TR");
}

function clearChatSearchHighlights() {
  document.querySelectorAll("mark.chat-search-hit").forEach((mark) => {
    const parent = mark.parentNode;
    if (!parent) return;
    parent.replaceChild(document.createTextNode(mark.textContent || ""), mark);
    parent.normalize();
  });
  document
    .querySelectorAll(".msg-card.search-match-active")
    .forEach((el) => el.classList.remove("search-match-active"));
}

function _highlightMatchesInElement(rootEl, rawQuery, outMarks) {
  const qNorm = _normSearch(rawQuery);
  const qLen = rawQuery.length;
  if (!qNorm || !qLen || !rootEl) return;

  const walker = document.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
      const p = node.parentElement;
      if (!p || p.closest(_SEARCH_SKIP_SELECTOR)) return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    },
  });

  const textNodes = [];
  let cur;
  while ((cur = walker.nextNode())) {
    textNodes.push(cur);
  }

  for (const node of textNodes) {
    const orig = node.nodeValue || "";
    const low = _normSearch(orig);
    if (!low.includes(qNorm)) continue;

    // If Turkish lowercase changes string length (rare İ/I edge case), fall back to standard toLowerCase
    const useLow = low.length === orig.length ? low : orig.toLowerCase();
    const useQ = low.length === orig.length ? qNorm : rawQuery.toLowerCase();
    if (!useLow.includes(useQ)) continue;

    const frag = document.createDocumentFragment();
    let lastIdx = 0;
    let pos = useLow.indexOf(useQ, 0);
    while (pos !== -1) {
      if (pos > lastIdx) {
        frag.appendChild(document.createTextNode(orig.slice(lastIdx, pos)));
      }
      const mark = document.createElement("mark");
      mark.className = "chat-search-hit";
      mark.textContent = orig.slice(pos, pos + useQ.length);
      frag.appendChild(mark);
      outMarks.push(mark);
      lastIdx = pos + useQ.length;
      pos = useLow.indexOf(useQ, lastIdx);
    }
    if (lastIdx < orig.length) {
      frag.appendChild(document.createTextNode(orig.slice(lastIdx)));
    }
    if (node.parentNode) {
      node.parentNode.replaceChild(frag, node);
    }
  }
}

export function openChatSearch(focusStarred = false, renderMessagesFn = null) {
  const bar = document.getElementById("chatSearchBar");
  const inp = document.getElementById("chatSearchInput");
  if (!bar || !inp) return;
  state.chatSearchOpen = true;
  if (focusStarred) state.chatSearchStarredOnly = true;
  bar.classList.remove("hidden");
  syncStarFilterButton();
  inp.focus();
  inp.select();
  runChatSearch(inp.value, renderMessagesFn);
}

export function closeChatSearch() {
  const bar = document.getElementById("chatSearchBar");
  if (bar) bar.classList.add("hidden");
  state.chatSearchOpen = false;
  state.chatSearchQuery = "";
  state.chatSearchMatches = [];
  state.chatSearchIndex = -1;
  state.chatSearchStarredOnly = false;
  clearChatSearchHighlights();
}

export function syncStarFilterButton() {
  const btn = document.getElementById("btnChatSearchStarred");
  if (!btn) return;
  btn.classList.toggle("active", Boolean(state.chatSearchStarredOnly));
}

export function runChatSearch(query, renderMessagesFn = null) {
  const rawQ = String(query || "").trim();
  const q = _normSearch(rawQ);
  state.chatSearchQuery = q;
  const starredOnly = Boolean(state.chatSearchStarredOnly);

  clearChatSearchHighlights();

  if (!rawQ && !starredOnly) {
    state.chatSearchMatches = [];
    state.chatSearchIndex = -1;
    updateChatSearchCounter();
    return;
  }

  // Starred-only filter without a search word -> jump between starred message cards
  if (!rawQ && starredOnly) {
    const starredIds = (state.messages || []).filter((m) => m.is_starred).map((m) => m.id);
    state.chatSearchMatches = starredIds.map((id) => ({ type: "card", id }));
    state.chatSearchIndex = state.chatSearchMatches.length ? state.chatSearchMatches.length - 1 : -1;
    updateChatSearchCounter();
    if (state.chatSearchMatches.length) focusChatSearchMatch(renderMessagesFn);
    return;
  }

  // Ensure any older matching message outside the 15-message window is rendered into DOM
  const msgs = state.messages || [];
  let earliestMatchIdx = -1;
  const starredIdSet = new Set();
  for (let i = 0; i < msgs.length; i++) {
    const m = msgs[i];
    if (m.is_starred) starredIdSet.add(m.id);
    if (starredOnly && !m.is_starred) continue;
    if (_normSearch(m.content || "").includes(q) || String(m.content || "").toLowerCase().includes(rawQ.toLowerCase())) {
      if (earliestMatchIdx === -1) earliestMatchIdx = i;
    }
  }

  if (earliestMatchIdx >= 0) {
    const needed = msgs.length - earliestMatchIdx + 2;
    if (needed > (state.visibleMessageCount || 15)) {
      state.visibleMessageCount = Math.min(msgs.length, needed);
      if (typeof renderMessagesFn === "function") renderMessagesFn(false);
    }
  }

  // Highlight every matching word directly inside rendered .msg-body elements
  const marks = [];
  document.querySelectorAll("#messages .msg-card").forEach((card) => {
    const mid = card.dataset.msgid;
    if (starredOnly && mid && !starredIdSet.has(mid)) return;
    const body = card.querySelector(".msg-body");
    if (body) _highlightMatchesInElement(body, rawQ, marks);
  });

  state.chatSearchMatches = marks.map((el) => ({ type: "mark", el }));
  state.chatSearchIndex = state.chatSearchMatches.length ? state.chatSearchMatches.length - 1 : -1;
  updateChatSearchCounter();
  if (state.chatSearchMatches.length) {
    focusChatSearchMatch(renderMessagesFn);
  }
}

export function navigateChatSearch(delta, renderMessagesFn = null) {
  const matches = state.chatSearchMatches || [];
  if (!matches.length) return;
  state.chatSearchIndex = (state.chatSearchIndex + delta + matches.length) % matches.length;
  updateChatSearchCounter();
  focusChatSearchMatch(renderMessagesFn);
}

function updateChatSearchCounter() {
  const el = document.getElementById("chatSearchCount");
  if (!el) return;
  const total = (state.chatSearchMatches || []).length;
  if (!total) {
    el.textContent = state.chatSearchQuery || state.chatSearchStarredOnly ? "0 sonuç" : "";
  } else {
    el.textContent = `${state.chatSearchIndex + 1} / ${total}`;
  }
}

function focusChatSearchMatch(renderMessagesFn) {
  const matches = state.chatSearchMatches || [];
  const item = matches[state.chatSearchIndex];
  if (!item) return;

  document
    .querySelectorAll("mark.chat-search-hit.current")
    .forEach((el) => el.classList.remove("current"));
  document
    .querySelectorAll(".msg-card.search-match-active")
    .forEach((el) => el.classList.remove("search-match-active"));

  if (item.type === "mark" && item.el && item.el.isConnected) {
    item.el.classList.add("current");
    item.el.scrollIntoView({ behavior: "smooth", block: "center", inline: "nearest" });
    return;
  }

  if (item.type === "card" && item.id) {
    jumpToMessageById(item.id, renderMessagesFn);
    requestAnimationFrame(() => {
      const card = document.querySelector(`.msg-card[data-msgid="${CSS.escape(item.id)}"]`);
      if (card) card.classList.add("search-match-active");
    });
  }
}

// ------------------------------------------------------------------
// 4. Multi-Send One-Click Synthesis Strip (Sentezle / Çelişkiler / En İyisi)
// ------------------------------------------------------------------
export function findMultiReplyGroupEndingAt(messages, index) {
  const msg = messages[index];
  if (!msg || msg.role !== "assistant" || !msg.provider) return null;
  // Must be the LAST assistant reply before either end of list or a non-assistant message
  if (index + 1 < messages.length && messages[index + 1].role === "assistant") return null;

  const group = [];
  let i = index;
  while (i >= 0 && messages[i].role === "assistant" && messages[i].provider) {
    group.unshift(messages[i]);
    i--;
  }
  const uniqueProvs = new Set(group.map((m) => m.provider));
  if (group.length >= 2 && uniqueProvs.size >= 2) {
    return group;
  }
  return null;
}

export function buildMultiSynthesisBarHtml(groupMsgs) {
  const idsAttr = groupMsgs.map((m) => m.id).join(",");
  const provLabels = groupMsgs
    .map((m) => getProviderMeta(m.provider, state.selectedMode).label)
    .join(" + ");
  return `
    <div class="multi-synth-bar" data-synth-ids="${escapeHtml(idsAttr)}">
      <span class="multi-synth-hint">⚡ Çoklu yanıt (${escapeHtml(provLabels)}):</span>
      <button type="button" class="msg-act-btn synth-trigger-btn" data-synth-mode="synthesize" data-synth-ids="${escapeHtml(idsAttr)}" title="Tüm yanıtları tek bir nihai cevapta birleştir">🔀 Sentezle</button>
      <button type="button" class="msg-act-btn synth-trigger-btn" data-synth-mode="conflicts" data-synth-ids="${escapeHtml(idsAttr)}" title="Modeller arasındaki çelişkileri ve farklı varsayımları çıkar">⚖️ Çelişkileri Bul</button>
      <button type="button" class="msg-act-btn synth-trigger-btn" data-synth-mode="best" data-synth-ids="${escapeHtml(idsAttr)}" title="En doğru yanıtı gerekçesiyle seç ve eksikleri tamamla">🏆 En İyisini Seç</button>
      <div class="mini-ai-popover hidden" data-synth-popover>
        <div class="mini-ai-popover-title">Hangi AI değerlendirsin?</div>
        <button type="button" class="mini-ai-opt" data-synth-run-prov="gemini">✦ Gemini</button>
        <button type="button" class="mini-ai-opt" data-synth-run-prov="claude">◈ Claude</button>
        <button type="button" class="mini-ai-opt" data-synth-run-prov="codex">◉ ChatGPT</button>
      </div>
    </div>
  `;
}

export function buildSynthesisPrompt(mode, groupMsgs) {
  const names = groupMsgs
    .map((m) => getProviderMeta(m.provider, state.selectedMode).label)
    .join(", ");
  if (mode === "conflicts") {
    return `Yukarıdaki son soruya farklı yapay zekaların (${names}) verdiği yanıtları bağımsız bir hakem olarak karşılaştır:
1. Ortak kabul edilen noktaları kısaca listele.
2. Modeller arasındaki **çelişkileri, farklı varsayımları ve hesap/mantık farklarını** tablo halinde göster.
3. Hangisinin haklı olduğunu teknik gerekçesiyle açıkla; emin olunmayan hesaplar varsa özellikle belirt.`;
  }
  if (mode === "best") {
    return `Yukarıdaki son soruya farklı yapay zekaların (${names}) verdiği yanıtları değerlendir:
1. Her yanıtın güçlü ve zayıf yönlerini 1-2 cümleyle özetle.
2. **En doğru ve kapsamlı yanıtı** gerekçesiyle seç.
3. Seçilen yanıtta eksik kalan önemli bir detay varsa tamamla.`;
  }
  return `Yukarıdaki son soruya farklı yapay zekaların (${names}) verdiği yanıtları sentezleyerek **tek, tutarlı, hatasız ve en kapsamlı nihai cevabı** oluştur. Modeller arasında bir çelişki veya hata varsa doğrusunu seçip kısaca not düş.`;
}

// ------------------------------------------------------------------
// 5. Interrupted Autopilot Recovery Banner
// ------------------------------------------------------------------
export function renderInterruptedAutopilotBanner(selectThreadFn) {
  const host = document.getElementById("interruptedAutopilotBanner");
  if (!host) return;
  const list = state.interruptedAutopilotPlans || [];
  if (!list.length) {
    host.classList.add("hidden");
    host.innerHTML = "";
    return;
  }
  const first = list[0];
  const extra = list.length > 1 ? ` (+${list.length - 1} daha)` : "";
  host.classList.remove("hidden");
  host.innerHTML = `
    <div class="interrupted-ap-inner">
      <span>⚠️ <b>Yarım kalan Otopilot bulundu:</b> ${escapeHtml(String(first.goal || "").slice(0, 75))}${extra} (Faz ${(first.current_phase_idx || 0) + 1}/${first.phase_count || "?"})</span>
      <div style="display:flex;gap:6px;align-items:center;">
        <button type="button" class="btn btn-sm btn-primary" id="btnJumpInterruptedAp">Sohbete Git & Devam Et</button>
        <button type="button" class="btn btn-sm" id="btnDismissInterruptedAp" title="Bildirimi kapat">✕</button>
      </div>
    </div>
  `;
  const jumpBtn = document.getElementById("btnJumpInterruptedAp");
  if (jumpBtn) {
    jumpBtn.onclick = async () => {
      state.interruptedAutopilotPlans = list.slice(1);
      renderInterruptedAutopilotBanner(selectThreadFn);
      if (typeof selectThreadFn === "function") {
        await selectThreadFn(first.thread_id);
      }
    };
  }
  const dismissBtn = document.getElementById("btnDismissInterruptedAp");
  if (dismissBtn) {
    dismissBtn.onclick = () => {
      state.interruptedAutopilotPlans = [];
      renderInterruptedAutopilotBanner(selectThreadFn);
    };
  }
}
