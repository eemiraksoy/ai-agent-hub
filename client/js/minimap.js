import { renderMessages } from "./messages.js";
import { escapeHtml, formatTime, state } from "./state.js";

// ------------------------------------------------------------------
// Antigravity-style Vertical Turn Navigator Minimap
// ------------------------------------------------------------------
let _minimapTurnsCache = [];

export function _cleanMinimapSnippet(raw, maxLen = 180) {
  return String(raw || "")
    .replace(/```[\s\S]*?```/g, "[kod]")
    .replace(/<[^>]+>/g, " ")
    .replace(/[#*_`>]/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, maxLen);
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

  _minimapTurnsCache = turns;
  const total = turns.length;
  if (total < 2) {
    rail.classList.add("hidden");
    rail.innerHTML = "";
    return;
  }

  // Match Antigravity look: older turns as vertical pills, recent ~10 turns as crisp dots
  const recentCount = Math.min(10, total);
  const olderCount = total - recentCount;
  const displayItems = [];

  if (olderCount > 0) {
    const maxOlderBars = 12;
    if (olderCount <= maxOlderBars) {
      for (let i = 0; i < olderCount; i++) {
        displayItems.push({ turn: turns[i], isBar: true });
      }
    } else {
      for (let b = 0; b < maxOlderBars; b++) {
        const idx = Math.min(olderCount - 1, Math.floor((b * olderCount) / maxOlderBars));
        displayItems.push({ turn: turns[idx], isBar: true });
      }
    }
  }
  for (let i = total - recentCount; i < total; i++) {
    displayItems.push({ turn: turns[i], isBar: false });
  }

  rail.classList.remove("hidden");
  rail.innerHTML = displayItems
    .map(({ turn, isBar }, pos) => {
      const isLast = pos === displayItems.length - 1;
      return `<button type="button" class="minimap-node ${isBar ? "is-bar" : "is-dot"} ${isLast ? "active" : ""}" data-mm-turn="${turn.turnNum - 1}" data-mm-mid="${escapeHtml(turn.msgId)}" aria-label="Mesaj ${turn.turnNum} / ${total}"></button>`;
    })
    .join("");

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

  const nodes = rail.querySelectorAll(".minimap-node");
  let matched = false;
  nodes.forEach((n) => {
    const isMatch = n.getAttribute("data-mm-mid") === activeMid;
    n.classList.toggle("active", isMatch);
    if (isMatch) matched = true;
  });
  if (!matched && nodes.length) {
    // Highlight nearest node by turn index
    const activeIdx = _minimapTurnsCache.findIndex((t) => t.msgId === activeMid);
    if (activeIdx >= 0) {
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
  const totalMsgs = state.messages.length;
  const neededVisible = totalMsgs - turn.msgIndex + 2;
  if (neededVisible > (state.visibleMessageCount || 15)) {
    state.visibleMessageCount = neededVisible;
    renderMessages(false);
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
    tip.classList.add("hidden");
  });

  rail.addEventListener("click", (e) => {
    const node = e.target.closest(".minimap-node");
    if (!node) return;
    jumpToMinimapTurn(Number(node.dataset.mmTurn));
  });
}
