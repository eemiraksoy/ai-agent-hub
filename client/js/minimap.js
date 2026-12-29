import { renderMessages } from "./messages.js";
import { escapeHtml, formatTime, state } from "./state.js";

// ------------------------------------------------------------------
// Antigravity-style Vertical Turn Navigator Minimap
// ------------------------------------------------------------------
let _minimapTurnsCache = [];
let _minimapThreadId = null;
let _minimapFocusTurn = -1;
let _minimapWindowStart = 0;
let _minimapWindowEnd = 0;
let _minimapHovering = false;

export function _cleanMinimapSnippet(raw, maxLen = 180) {
  return String(raw || "")
    .replace(/```[\s\S]*?```/g, "[kod]")
    .replace(/<[^>]+>/g, " ")
    .replace(/[#*_`>]/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, maxLen);
}

function _sampleBars(turns, startIdx, endIdx, maxBars, preferEnd = false) {
  // Sample evenly from [startIdx, endIdx] inclusive, always keeping boundary turn
  const count = endIdx - startIdx + 1;
  if (count <= 0 || maxBars <= 0) return [];
  if (count <= maxBars) {
    const res = [];
    for (let i = startIdx; i <= endIdx; i++) res.push({ turn: turns[i], isBar: true });
    return res;
  }
  const indices = new Set();
  for (let b = 0; b < maxBars; b++) {
    const frac = maxBars === 1 ? (preferEnd ? 1 : 0) : b / (maxBars - 1);
    const idx = startIdx + Math.round(frac * (count - 1));
    indices.add(Math.max(startIdx, Math.min(endIdx, idx)));
  }
  if (preferEnd) indices.add(endIdx);
  else indices.add(startIdx);
  return Array.from(indices)
    .sort((a, b) => a - b)
    .map((i) => ({ turn: turns[i], isBar: true }));
}

function _renderMinimapNodes(focusIdx) {
  const rail = document.getElementById("chatMinimapRail");
  if (!rail) return;
  const turns = _minimapTurnsCache;
  const total = turns.length;
  if (total < 2) {
    rail.classList.add("hidden");
    rail.innerHTML = "";
    return;
  }

  const clampedFocus = Math.max(0, Math.min(total - 1, focusIdx < 0 ? total - 1 : focusIdx));
  _minimapFocusTurn = clampedFocus;

  // Dynamic zoom window of ~11 consecutive crisp dots centered around current turn
  const dotWindowSize = Math.min(11, total);
  const half = Math.floor(dotWindowSize / 2);
  let winStart = clampedFocus - half;
  let winEnd = winStart + dotWindowSize - 1;
  if (winStart < 0) {
    winStart = 0;
    winEnd = Math.min(total - 1, dotWindowSize - 1);
  } else if (winEnd >= total) {
    winEnd = total - 1;
    winStart = Math.max(0, total - dotWindowSize);
  }
  _minimapWindowStart = winStart;
  _minimapWindowEnd = winEnd;

  const aboveCount = winStart;
  const belowCount = total - 1 - winEnd;
  const totalBarBudget = 12;

  let aboveBars = 0;
  let belowBars = 0;
  if (aboveCount > 0 && belowCount > 0) {
    aboveBars = Math.max(2, Math.min(totalBarBudget - 2, Math.round((totalBarBudget * aboveCount) / (aboveCount + belowCount))));
    belowBars = Math.max(2, totalBarBudget - aboveBars);
  } else if (aboveCount > 0) {
    aboveBars = totalBarBudget;
  } else if (belowCount > 0) {
    belowBars = totalBarBudget;
  }

  const displayItems = [];
  if (aboveCount > 0) {
    displayItems.push(..._sampleBars(turns, 0, winStart - 1, aboveBars, false));
  }
  for (let i = winStart; i <= winEnd; i++) {
    displayItems.push({ turn: turns[i], isBar: false });
  }
  if (belowCount > 0) {
    displayItems.push(..._sampleBars(turns, winEnd + 1, total - 1, belowBars, true));
  }

  rail.classList.remove("hidden");
  rail.innerHTML = displayItems
    .map(({ turn, isBar }) => {
      const idx = turn.turnNum - 1;
      const isActive = idx === clampedFocus;
      return `<button type="button" class="minimap-node ${isBar ? "is-bar" : "is-dot"} ${isActive ? "active" : ""}" data-mm-turn="${idx}" data-mm-mid="${escapeHtml(turn.msgId)}" aria-label="Mesaj ${turn.turnNum} / ${total}"></button>`;
    })
    .join("");
}

export function renderChatMinimap() {
  const rail = document.getElementById("chatMinimapRail");
  const tip = document.getElementById("chatMinimapTooltip");
  if (!rail) return;
  if (tip) tip.classList.add("hidden");

  const msgs = state.messages || [];
  const turns = [];
  for (let i = 0; i < msgs.length; i++) {
    const m = msgs[i];
    if (m.role !== "user") continue;
    let reply = null;
    for (let j = i + 1; j < msgs.length; j++) {
      if (msgs[j].role === "user") break;
      if (msgs[j].role === "assistant" && msgs[j].content) {
        reply = msgs[j];
        break;
      }
    }
    turns.push({
      turnNum: turns.length + 1,
      msgIndex: i,
      msgId: m.id,
      userText: _cleanMinimapSnippet(m.content || "(Ek dosya)", 140),
      replyText: reply ? _cleanMinimapSnippet(reply.content, 200) : "",
      timeStr: formatTime(reply?.created_at || m.created_at),
    });
  }

  const curTid = state.activeThread?.id || null;
  if (curTid !== _minimapThreadId) {
    _minimapThreadId = curTid;
    _minimapFocusTurn = -1;
  }

  _minimapTurnsCache = turns;
  const total = turns.length;
  if (total < 2) {
    _minimapFocusTurn = -1;
    rail.classList.add("hidden");
    rail.innerHTML = "";
    return;
  }

  // Keep current zoom focus if still valid for this thread; otherwise focus latest turn
  const initialFocus =
    _minimapFocusTurn >= 0 && _minimapFocusTurn < total ? _minimapFocusTurn : total - 1;
  _renderMinimapNodes(initialFocus);
  updateActiveMinimapDot();
}

export function updateActiveMinimapDot() {
  const rail = document.getElementById("chatMinimapRail");
  const sc = document.getElementById("messagesScroll");
  if (!rail || rail.classList.contains("hidden") || !sc) return;

  const cards = document.querySelectorAll("#messagesInner .msg-card.user");
  if (!cards.length) return;
  const scRect = sc.getBoundingClientRect();
  const focusY = scRect.top + scRect.height * 0.35;
  let activeMid = cards[cards.length - 1].getAttribute("data-msgid");
  for (const c of cards) {
    const r = c.getBoundingClientRect();
    if (r.top <= focusY) {
      activeMid = c.getAttribute("data-msgid");
    } else {
      break;
    }
  }

  const activeIdx = _minimapTurnsCache.findIndex((t) => t.msgId === activeMid);

  // Dynamically re-center the zoomed dot window when user scrolls outside current window
  if (
    activeIdx >= 0 &&
    !_minimapHovering &&
    (activeIdx < _minimapWindowStart || activeIdx > _minimapWindowEnd)
  ) {
    _renderMinimapNodes(activeIdx);
  }

  const nodes = rail.querySelectorAll(".minimap-node");
  let matched = false;
  nodes.forEach((n) => {
    const isMatch = n.getAttribute("data-mm-mid") === activeMid;
    n.classList.toggle("active", isMatch);
    if (isMatch) matched = true;
  });
  if (!matched && nodes.length && activeIdx >= 0) {
    let bestNode = nodes[0];
    let bestDist = Infinity;
    nodes.forEach((n) => {
      const d = Math.abs(Number(n.dataset.mmTurn) - activeIdx);
      if (d < bestDist) {
        bestDist = d;
        bestNode = n;
      }
    });
    bestNode.classList.add("active");
  }
}

export function scrollMessageCardIntoView(el, align = "start") {
  const sc = document.getElementById("messagesScroll");
  if (!el || !sc) return;
  const scRect = sc.getBoundingClientRect();
  const elRect = el.getBoundingClientRect();
  let targetTop;
  if (align === "center") {
    targetTop = sc.scrollTop + (elRect.top - scRect.top) - Math.max(16, (scRect.height - elRect.height) / 2);
  } else {
    targetTop = sc.scrollTop + (elRect.top - scRect.top) - 16;
  }
  sc.scrollTo({ top: Math.max(0, targetTop), behavior: "smooth" });
  // Ensure outer shell containers never shift horizontally/vertically
  const shell = document.querySelector(".app-shell");
  if (shell) {
    shell.scrollLeft = 0;
    shell.scrollTop = 0;
  }
}

export function jumpToMinimapTurn(turnIdx) {
  const turn = _minimapTurnsCache[turnIdx];
  if (!turn) return;
  // Re-center the zoomed dot window around the jumped-to turn so nearby messages (±5) become crisp individual dots!
  _renderMinimapNodes(turnIdx);
  const totalMsgs = state.messages.length;
  const neededVisible = totalMsgs - turn.msgIndex + 2;
  if (neededVisible > (state.visibleMessageCount || 15)) {
    state.visibleMessageCount = neededVisible;
    renderMessages(false);
    // Keep zoom centered on the clicked turn after renderMessages re-renders minimap
    _renderMinimapNodes(turnIdx);
  }
  requestAnimationFrame(() => {
    const el = document.querySelector(`#messagesInner .msg-card[data-msgid="${CSS.escape(turn.msgId)}"]`);
    if (el) {
      state._suppressScrollLoadUntil = Date.now() + 600;
      scrollMessageCardIntoView(el, "start");
      el.classList.add("minimap-flash");
      setTimeout(() => el.classList.remove("minimap-flash"), 950);
    }
  });
}

export function bindChatMinimapEvents() {
  const rail = document.getElementById("chatMinimapRail");
  const tip = document.getElementById("chatMinimapTooltip");
  if (!rail || !tip) return;

  rail.addEventListener("mouseenter", () => {
    _minimapHovering = true;
  });

  rail.addEventListener("mouseover", (e) => {
    const node = e.target.closest(".minimap-node");
    if (!node) return;
    const idx = Number(node.dataset.mmTurn);
    const turn = _minimapTurnsCache[idx];
    if (!turn) return;
    const total = _minimapTurnsCache.length;
    tip.innerHTML = `
      <div class="minimap-tip-title">${escapeHtml(turn.userText || "(Mesaj)")}</div>
      ${turn.replyText ? `<div class="minimap-tip-reply">${escapeHtml(turn.replyText)}</div>` : ""}
      <div class="minimap-tip-foot">
        <span>${turn.turnNum} / ${total}</span>
        <span>${escapeHtml(turn.timeStr || "")}</span>
      </div>
    `;
    tip.classList.remove("hidden");
    const colRect = rail.parentElement.getBoundingClientRect();
    const nodeRect = node.getBoundingClientRect();
    const tipH = tip.offsetHeight || 110;
    const desiredTop = nodeRect.top - colRect.top + nodeRect.height / 2 - tipH / 2;
    const clampedTop = Math.max(12, Math.min(colRect.height - tipH - 12, desiredTop));
    tip.style.top = `${clampedTop}px`;
  });

  rail.addEventListener("mouseleave", () => {
    _minimapHovering = false;
    tip.classList.add("hidden");
  });

  rail.addEventListener("click", (e) => {
    const node = e.target.closest(".minimap-node");
    if (!node) return;
    jumpToMinimapTurn(Number(node.dataset.mmTurn));
  });
}
