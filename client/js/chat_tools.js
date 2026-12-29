import { apiFetch } from "./api.js";
import { scrollMessageCardIntoView } from "./minimap.js";
import { escapeHtml, getProviderMeta, state } from "./state.js";

// ------------------------------------------------------------------
// 1. Mesaj Kuyruğu (Message Queue while AI is running)
// ------------------------------------------------------------------
const _QUEUE_STORAGE_KEY = "relay_msg_queue_v1";

function _loadPersistedQueues() {
  try {
    const raw = localStorage.getItem(_QUEUE_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    const fresh = {};
    if (parsed && typeof parsed === "object") {
      for (const [tid, arr] of Object.entries(parsed)) {
        if (Array.isArray(arr) && arr.length) {
          fresh[tid] = arr;
        }
      }
    }
    state.messageQueueByThread = fresh;
  } catch {}
}

function _persistQueues() {
  try {
    const slim = {};
    for (const [tid, arr] of Object.entries(state.messageQueueByThread || {})) {
      if (Array.isArray(arr) && arr.length) slim[tid] = arr;
    }
    localStorage.setItem(_QUEUE_STORAGE_KEY, JSON.stringify(slim));
  } catch {}
}

if (typeof localStorage !== "undefined") {
  _loadPersistedQueues();
}
if (typeof window !== "undefined") {
  window.addEventListener("storage", (ev) => {
    if (ev.key === _QUEUE_STORAGE_KEY) {
      _loadPersistedQueues();
      renderMessageQueueBar();
    }
  });
}

export function getThreadQueue(threadId) {
  if (!threadId) return [];
  if (!state.messageQueueByThread[threadId]) {
    state.messageQueueByThread[threadId] = [];
  }
  return state.messageQueueByThread[threadId];
}

export function enqueueMessageForThread(threadId, item) {
  if (!threadId || !item) return;
  _loadPersistedQueues();
  const q = getThreadQueue(threadId);
  q.push({
    id: `q-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    ...item,
  });
  _persistQueues();
  renderMessageQueueBar();
}

export function clearThreadQueue(threadId) {
  if (!threadId) return;
  _loadPersistedQueues();
  delete state.messageQueueByThread[threadId];
  _persistQueues();
  renderMessageQueueBar();
}

export function removeQueuedMessage(threadId, queueId) {
  if (!threadId) return;
  _loadPersistedQueues();
  const q = getThreadQueue(threadId);
  state.messageQueueByThread[threadId] = q.filter((x) => x.id !== queueId);
  _persistQueues();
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
  if (state.activeThreadIds.has(threadId)) return;

  const _doFlush = async () => {
    // Re-read latest queue from localStorage inside lock so multi-tab never double-sends!
    _loadPersistedQueues();
    const q = getThreadQueue(threadId);
    if (!q.length || state.activeThreadIds.has(threadId)) return;

    const next = q.shift();
    _persistQueues();
    renderMessageQueueBar();
    if (!next) return;

    // If user is currently viewing this thread, route through normal sendMessage for optimistic UI
    if (state.activeThread && state.activeThread.id === threadId && typeof sendMessageFn === "function") {
      state.selectedProvider = next.provider || state.selectedProvider;
      state.selectedModel = next.model ?? state.selectedModel;
      state.selectedEffort = next.effort ?? state.selectedEffort;
      try {
        await sendMessageFn(next.text, next.provider, {
          attachments: next.attachments || [],
          model: next.model,
          effort: next.effort,
          mode: next.mode,
          referenced_thread_ids: next.referenced_thread_ids || [],
        });
      } catch (err) {
        // Reload latest disk state before restoring so another tab's edits are never clobbered
        _loadPersistedQueues();
        const freshQ = getThreadQueue(threadId);
        freshQ.unshift(next);
        _persistQueues();
        renderMessageQueueBar();
        console.error("Queued message send failed (restored to queue):", err);
      }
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
      _loadPersistedQueues();
      const freshQ = getThreadQueue(threadId);
      freshQ.unshift(next);
      _persistQueues();
      renderMessageQueueBar();
      console.error("Queued message send failed (restored to queue):", err);
    }
  };

  if (typeof navigator !== "undefined" && navigator.locks && typeof navigator.locks.request === "function") {
    await navigator.locks.request(
      `relay_queue_flush_${threadId}`,
      { ifAvailable: true },
      async (lock) => {
        if (!lock) return;
        await _doFlush();
      }
    );
  } else {
    await _doFlush();
  }
}

export async function flushIdleQueuedThreads(sendMessageFn) {
  _loadPersistedQueues();
  const tids = Object.keys(state.messageQueueByThread || {});
  for (const tid of tids) {
    if (!state.activeThreadIds.has(tid) && getThreadQueue(tid).length > 0) {
      await flushNextQueuedMessage(tid, sendMessageFn);
    }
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
// 3. In-Chat Search (Ctrl+F) — Zero-lag word highlight & direct scroll
// ------------------------------------------------------------------
const _SEARCH_SKIP_SELECTOR = "script, style, svg, .katex, .katex-mathml, button, input, textarea";
const _MAX_MARKS_PER_CARD = 120;
let _chatSearchDebounceTimer = null;

function _normSearch(s) {
  return String(s || "").toLocaleLowerCase("tr-TR");
}

function clearChatSearchHighlights() {
  const parents = new Set();
  document.querySelectorAll("mark.chat-search-hit").forEach((mark) => {
    const parent = mark.parentNode;
    if (!parent) return;
    parent.replaceChild(document.createTextNode(mark.textContent || ""), mark);
    parents.add(parent);
  });
  parents.forEach((p) => {
    try {
      p.normalize();
    } catch (_e) {}
  });
  document
    .querySelectorAll(".msg-card.search-match-active")
    .forEach((el) => el.classList.remove("search-match-active"));
}

function _findTextMatchPositions(orig, rawQuery) {
  if (!orig || !rawQuery) return [];
  const qNorm = _normSearch(rawQuery);
  const trLow = _normSearch(orig);
  let useLow = trLow;
  let useQ = qNorm;
  if (trLow.length !== orig.length || !trLow.includes(qNorm)) {
    const stdLow = orig.toLowerCase();
    const stdQ = rawQuery.toLowerCase();
    if (!stdLow.includes(stdQ)) return [];
    useLow = stdLow;
    useQ = stdQ;
  }
  const positions = [];
  let pos = useLow.indexOf(useQ, 0);
  while (pos !== -1 && positions.length < _MAX_MARKS_PER_CARD) {
    positions.push([pos, useQ.length]);
    pos = useLow.indexOf(useQ, pos + useQ.length);
  }
  return positions;
}

function _highlightMatchesInCard(cardEl, rawQuery) {
  const body = cardEl?.querySelector(".msg-content");
  if (!body || !rawQuery) return [];
  // Expand collapsed long message so the matched word is visible and scrollable
  if (body.classList.contains("is-collapsed")) {
    body.classList.remove("is-collapsed");
    const expBtn = cardEl.querySelector(".msg-expand-btn");
    if (expBtn) expBtn.remove();
  }

  const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT, {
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

  const outMarks = [];
  for (const node of textNodes) {
    if (outMarks.length >= _MAX_MARKS_PER_CARD) break;
    const orig = node.nodeValue || "";
    const hits = _findTextMatchPositions(orig, rawQuery);
    if (!hits.length) continue;

    const frag = document.createDocumentFragment();
    let lastIdx = 0;
    for (const [pos, len] of hits) {
      if (outMarks.length >= _MAX_MARKS_PER_CARD) break;
      if (pos > lastIdx) {
        frag.appendChild(document.createTextNode(orig.slice(lastIdx, pos)));
      }
      const mark = document.createElement("mark");
      mark.className = "chat-search-hit";
      mark.textContent = orig.slice(pos, pos + len);
      frag.appendChild(mark);
      outMarks.push(mark);
      lastIdx = pos + len;
    }
    if (lastIdx < orig.length) {
      frag.appendChild(document.createTextNode(orig.slice(lastIdx)));
    }
    if (node.parentNode) {
      node.parentNode.replaceChild(frag, node);
    }
  }
  return outMarks;
}

function _countOccurrences(haystack, needle) {
  if (!needle || !haystack) return 0;
  let count = 0;
  let pos = haystack.indexOf(needle, 0);
  while (pos !== -1 && count < _MAX_MARKS_PER_CARD) {
    count++;
    pos = haystack.indexOf(needle, pos + needle.length);
  }
  return count;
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
  if (inp.value.trim() || state.chatSearchStarredOnly) {
    runChatSearch(inp.value, renderMessagesFn);
  } else {
    updateChatSearchCounter();
  }
}

export function closeChatSearch() {
  if (_chatSearchDebounceTimer) {
    clearTimeout(_chatSearchDebounceTimer);
    _chatSearchDebounceTimer = null;
  }
  const bar = document.getElementById("chatSearchBar");
  if (bar) bar.classList.add("hidden");
  state.chatSearchOpen = false;
  state.chatSearchQuery = "";
  state.chatSearchRawQuery = "";
  state.chatSearchMatches = [];
  state.chatSearchIndex = -1;
  state.chatSearchStarredOnly = false;
  state._highlightedSearchMsgId = null;
  clearChatSearchHighlights();
}

export function syncStarFilterButton() {
  const btn = document.getElementById("btnChatSearchStarred");
  if (!btn) return;
  btn.classList.toggle("active", Boolean(state.chatSearchStarredOnly));
}

export function scheduleChatSearch(query, renderMessagesFn = null) {
  if (_chatSearchDebounceTimer) clearTimeout(_chatSearchDebounceTimer);
  _chatSearchDebounceTimer = setTimeout(() => {
    _chatSearchDebounceTimer = null;
    runChatSearch(query, renderMessagesFn);
  }, 150);
}

export function runChatSearch(query, renderMessagesFn = null) {
  const rawQ = String(query || "").trim();
  const q = _normSearch(rawQ);
  state.chatSearchRawQuery = rawQ;
  state.chatSearchQuery = q;
  state._highlightedSearchMsgId = null;
  const starredOnly = Boolean(state.chatSearchStarredOnly);

  clearChatSearchHighlights();

  if (!rawQ && !starredOnly) {
    state.chatSearchMatches = [];
    state.chatSearchIndex = -1;
    updateChatSearchCounter();
    return;
  }

  // Fast pure-JS scan over state.messages (NEVER re-renders DOM upfront!)
  const matches = [];
  const rawLower = rawQ.toLowerCase();
  for (const m of state.messages || []) {
    if (starredOnly && !m.is_starred) continue;
    if (!rawQ) {
      matches.push({ type: "card", id: m.id, occ: 0 });
      continue;
    }
    const content = String(m.content || "");
    const cnt = _findTextMatchPositions(content, rawQ).length;
    if (cnt > 0) {
      for (let occ = 0; occ < cnt; occ++) {
        matches.push({ type: "word", id: m.id, occ });
      }
    } else if (String(m.provider || "").toLowerCase().includes(rawLower)) {
      matches.push({ type: "card", id: m.id, occ: 0 });
    }
  }

  state.chatSearchMatches = matches;
  state.chatSearchIndex = matches.length ? matches.length - 1 : -1;
  updateChatSearchCounter();
  if (matches.length) {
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

function _activateMarkInCard(card, rawQ, occIndex) {
  let marks;
  if (state._highlightedSearchMsgId === card.dataset.msgid) {
    marks = Array.from(card.querySelectorAll("mark.chat-search-hit"));
  } else {
    clearChatSearchHighlights();
    marks = _highlightMatchesInCard(card, rawQ);
    state._highlightedSearchMsgId = card.dataset.msgid;
  }

  document
    .querySelectorAll("mark.chat-search-hit.current")
    .forEach((el) => el.classList.remove("current"));

  if (marks.length) {
    const target = marks[Math.min(occIndex, marks.length - 1)];
    target.classList.add("current");
    target.scrollIntoView({ behavior: "smooth", block: "center", inline: "nearest" });
  } else {
    // Fallback if match only existed inside KaTeX formula / skipped DOM node
    card.scrollIntoView({ behavior: "smooth", block: "center" });
    card.classList.add("search-match-active");
  }
}

function focusChatSearchMatch(renderMessagesFn) {
  const matches = state.chatSearchMatches || [];
  const item = matches[state.chatSearchIndex];
  if (!item || !item.id) return;

  if (item.type === "card") {
    clearChatSearchHighlights();
    state._highlightedSearchMsgId = null;
    jumpToMessageById(item.id, renderMessagesFn);
    requestAnimationFrame(() => {
      const card = document.querySelector(`.msg-card[data-msgid="${CSS.escape(item.id)}"]`);
      if (card) card.classList.add("search-match-active");
    });
    return;
  }

  const rawQ = state.chatSearchRawQuery || state.chatSearchQuery || "";
  const existingCard = document.querySelector(`.msg-card[data-msgid="${CSS.escape(item.id)}"]`);
  if (existingCard) {
    _activateMarkInCard(existingCard, rawQ, item.occ || 0);
    return;
  }

  // Only load older messages into DOM when the user actually navigates to an older message
  const idx = (state.messages || []).findIndex((m) => m.id === item.id);
  if (idx >= 0 && typeof renderMessagesFn === "function") {
    const needed = state.messages.length - idx + 2;
    if (needed > (state.visibleMessageCount || 15)) {
      state.visibleMessageCount = Math.min(state.messages.length, needed);
      state._highlightedSearchMsgId = null;
      renderMessagesFn(false);
    }
  }
  requestAnimationFrame(() => {
    const card = document.querySelector(`.msg-card[data-msgid="${CSS.escape(item.id)}"]`);
    if (card) _activateMarkInCard(card, rawQ, item.occ || 0);
  });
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
