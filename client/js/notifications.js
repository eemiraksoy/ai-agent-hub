import { selectThread } from "./sidebar.js";
import { escapeHtml, getProviderMeta, state } from "./state.js";

export function playSoftNotificationChime() {
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(660, now);
    osc.frequency.exponentialRampToValueAtTime(880, now + 0.11);
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.exponentialRampToValueAtTime(0.055, now + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.22);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + 0.23);
    setTimeout(() => ctx.close().catch(() => {}), 400);
  } catch (_e) {
    // ignore audio autoplay restrictions
  }
}

export function updateNotificationStatusUi() {
  const chk = document.getElementById("chkNotifyReplies");
  const st = document.getElementById("notifyPermStatus");
  if (chk) chk.checked = Boolean(state.notifyEnabled);
  if (!st) return;
  if (!("Notification" in window)) {
    st.textContent = "Tarayıcı desteklemiyor";
    return;
  }
  const p = Notification.permission;
  if (p === "granted") st.textContent = "✓ İzin verildi";
  else if (p === "denied") st.textContent = "⚠ Tarayıcıda engelli (adres çubuğundan izin verin)";
  else st.textContent = "İlk mesajda izin istenecek";
}

export async function ensureNotificationPermission() {
  if (!state.notifyEnabled || !("Notification" in window)) return false;
  if (Notification.permission === "granted") return true;
  if (Notification.permission === "denied") {
    updateNotificationStatusUi();
    return false;
  }
  try {
    const perm = await Notification.requestPermission();
    updateNotificationStatusUi();
    return perm === "granted";
  } catch {
    return false;
  }
}

const _activeOsNotifications = new Map();
const _notifiedMessageIds = new Set();

export function closeTrackedNotification(key) {
  const n = _activeOsNotifications.get(key);
  if (n) {
    try {
      n.close();
    } catch (_e) {}
    _activeOsNotifications.delete(key);
  }
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker
      .getRegistration("/")
      .then((reg) => reg || navigator.serviceWorker.getRegistration())
      .then((reg) => {
        if (!reg || !reg.getNotifications) return;
        return reg.getNotifications({ tag: `relay-${key}` }).then((list) => {
          list.forEach((item) => {
            try {
              item.close();
            } catch (_e) {}
          });
        });
      })
      .catch(() => {});
  }
}

export async function closeThreadNotifications(threadId) {
  if (!threadId) return;
  const replyPrefix = `relay-reply-${threadId}-`;
  const replyExact = `relay-reply-${threadId}`;
  for (const [k, n] of Array.from(_activeOsNotifications.entries())) {
    if (k === `reply-${threadId}` || k.startsWith(`reply-${threadId}-`)) {
      try {
        n.close();
      } catch (_e) {}
      _activeOsNotifications.delete(k);
    }
  }
  if ("serviceWorker" in navigator) {
    try {
      const reg =
        (await navigator.serviceWorker.getRegistration("/")) ||
        (await navigator.serviceWorker.getRegistration());
      if (!reg || !reg.getNotifications) return;
      const list = await reg.getNotifications();
      list.forEach((item) => {
        const tag = String(item.tag || "");
        const isReplyForThread =
          tag === replyExact ||
          tag.startsWith(replyPrefix) ||
          (item.data?.kind === "reply" && item.data?.thread_id === threadId);
        if (isReplyForThread) {
          try {
            item.close();
          } catch (_e) {}
        }
      });
    } catch (_e) {}
  }
}

async function _getActiveSwRegistration() {
  if (!("serviceWorker" in navigator)) return null;
  try {
    let reg = await navigator.serviceWorker.getRegistration("/");
    if (!reg) reg = await navigator.serviceWorker.getRegistration();
    if (reg && reg.active && typeof reg.showNotification === "function") {
      return reg;
    }
  } catch (_e) {}
  return null;
}

export async function dispatchOsNotification({
  title,
  body,
  tag,
  trackKey,
  threadId,
  kind = "general",
  replaceThreadReplies = false,
  autoCloseMs = 0,
}) {
  if (!state.notifyEnabled || !("Notification" in window)) {
    return { ok: false, error: "disabled" };
  }
  if (Notification.permission !== "granted") {
    return { ok: false, error: `permission:${Notification.permission}` };
  }

  const cleanTag = tag || `relay-${trackKey || Date.now()}`;
  const opts = {
    body: String(body || ""),
    icon: "/icon-192.png",
    badge: "/badge-96.png",
    tag: cleanTag,
    renotify: true,
    silent: false,
    data: { thread_id: threadId || null, kind },
  };

  if (replaceThreadReplies && threadId) {
    await closeThreadNotifications(threadId);
  }

  // Prefer ServiceWorker showNotification so clicking focuses the EXISTING Relay window
  // instead of spawning a second duplicate window!
  try {
    const reg = await _getActiveSwRegistration();
    if (reg) {
      await reg.showNotification(title, opts);
      if (autoCloseMs > 0) {
        setTimeout(() => {
          reg
            .getNotifications({ tag: cleanTag })
            .then((list) => {
              list.forEach((item) => {
                try {
                  item.close();
                } catch (_e) {}
              });
            })
            .catch(() => {});
        }, autoCloseMs);
      }
      playSoftNotificationChime();
      return { ok: true, via: "service_worker" };
    }
  } catch (_e) {
    // fallback to window Notification API below
  }

  try {
    const n = new Notification(title, opts);
    if (trackKey) _activeOsNotifications.set(trackKey, n);
    n.onclick = () => {
      try {
        window.focus();
      } catch (_e) {}
      if (threadId && (!state.activeThread || state.activeThread.id !== threadId)) {
        selectThread(threadId);
      }
      n.close();
    };
    if (autoCloseMs > 0) {
      setTimeout(() => {
        try {
          n.close();
        } catch (_e) {}
        if (trackKey) _activeOsNotifications.delete(trackKey);
      }, autoCloseMs);
    }
    playSoftNotificationChime();
    return { ok: true, via: "window" };
  } catch (err) {
    return { ok: false, error: String(err?.message || err || "notification_failed") };
  }
}

export function showApprovalNotification(ev) {
  if (!state.notifyEnabled || !("Notification" in window)) return;
  if (Notification.permission !== "granted") return;
  // Only show Windows toast when Relay is NOT focused (user is in another window/app)
  if (!document.hidden && document.hasFocus()) return;

  const provLabel = getProviderMeta(ev.provider || "codex", "chat").label;
  const title = ev.approval?.title || "İşlem Onayı";
  const detail = String(ev.approval?.detail || "Devam etmek için onayınız gerekiyor.").slice(0, 120);
  const key = `approval-${ev.approval?.id || Date.now()}`;
  return dispatchOsNotification({
    title: `⚠️ Relay • ${provLabel} onay istiyor`,
    body: `${title}\n${detail}`,
    tag: `relay-${key}`,
    trackKey: key,
    threadId: ev.thread_id || null,
    autoCloseMs: 0,
  });
}

export function renderPendingApprovals() {
  const bar = document.getElementById("approvalRequestsBar");
  if (!bar) return;
  if (!state.pendingApprovals.length) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  bar.classList.remove("hidden");
  bar.innerHTML = state.pendingApprovals
    .map((a) => {
      const provLabel = getProviderMeta(a.provider || "codex", "chat").label;
      return `
        <div class="approval-req-card" data-aid="${escapeHtml(a.id)}">
          <div class="approval-req-info">
            <div class="approval-req-title">⚠️ ${escapeHtml(provLabel)} izin istiyor: <b>${escapeHtml(a.title || "İşlem")}</b></div>
            <div class="approval-req-detail">${escapeHtml(a.detail || "")}</div>
          </div>
          <div class="approval-req-actions">
            <button type="button" class="btn btn-sm btn-primary" data-approve-id="${escapeHtml(a.id)}" data-approve-dec="accept">✓ İzin Ver</button>
            <button type="button" class="btn btn-sm btn-danger" data-approve-id="${escapeHtml(a.id)}" data-approve-dec="decline">✕ Reddet</button>
          </div>
        </div>
      `;
    })
    .join("");
}

export async function showReplyNotification(ev, force = false) {
  if (!state.notifyEnabled || !("Notification" in window)) {
    return { ok: false, error: "disabled" };
  }
  if (Notification.permission !== "granted") {
    return { ok: false, error: `permission:${Notification.permission}` };
  }

  const msgId = ev.message?.id ? String(ev.message.id) : null;
  if (!force && msgId && _notifiedMessageIds.has(msgId)) {
    return { ok: false, error: "duplicate" };
  }

  const isBackground = document.hidden || !document.hasFocus();
  const isOtherThread =
    !state.activeThread || (ev.thread_id && state.activeThread.id !== ev.thread_id);
  if (!force && !isBackground && !isOtherThread) {
    return { ok: false, error: "focused" };
  }

  const provId = ev.message?.provider || ev.thread?.active_provider || "gemini";
  const provLabel = getProviderMeta(provId, ev.thread?.mode || "chat").label;
  const threadTitle = ev.thread?.title || "Relay Sohbeti";
  const rawBody = String(ev.message?.content || "Yanıt hazır.")
    .replace(/```[\s\S]*?```/g, "[kod]")
    .replace(/[#*_`>$]/g, "")
    .replace(/\s+/g, " ")
    .trim();
  const preview = rawBody.length > 115 ? rawBody.slice(0, 115) + "…" : rawBody;
  const uniqueSuffix = msgId || String(Date.now());
  const tid = ev.thread_id || "chat";

  const res = await dispatchOsNotification({
    title: `Relay • ${provLabel} yanıtladı`,
    body: `${threadTitle}\n${preview}`,
    tag: `relay-reply-${tid}-${uniqueSuffix}`,
    trackKey: `reply-${tid}-${uniqueSuffix}`,
    threadId: ev.thread_id || null,
    kind: "reply",
    replaceThreadReplies: !ev.multi_still_running,
    autoCloseMs: 0,
  });

  if (res && res.ok && msgId) {
    _notifiedMessageIds.add(msgId);
    if (_notifiedMessageIds.size > 200) {
      const first = _notifiedMessageIds.values().next().value;
      _notifiedMessageIds.delete(first);
    }
  }
  return res;
}
