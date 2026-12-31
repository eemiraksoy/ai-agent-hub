self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (_e) {
    data = { title: "Relay", body: event.data ? event.data.text() : "Yeni yanıt hazır." };
  }
  const title = data.title || "Relay";
  const options = {
    body: data.body || "AI yanıtı tamamlandı.",
    icon: "/icon-192.png",
    badge: "/badge-96.png",
    tag: data.tag || "relay-push",
    data: { thread_id: data.thread_id || null },
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const threadId = event.notification?.data?.thread_id || null;

  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((clientList) => {
        // Prefer an already-open Relay root chat window/tab and focus it instead of opening a duplicate!
        const origin = self.location.origin;
        const isRelayChatWin = (c) => {
          if (!c.url || !c.url.startsWith(origin)) return false;
          try {
            const p = new URL(c.url).pathname;
            return p === "/" || p === "/index.html";
          } catch (_e) {
            return false;
          }
        };
        const existing =
          clientList.find((c) => isRelayChatWin(c) && c.focused) ||
          clientList.find((c) => isRelayChatWin(c)) ||
          null;

        if (existing) {
          if (threadId) {
            try {
              existing.postMessage({ type: "relay_focus_thread", thread_id: threadId });
            } catch (_e) {}
          }
          if (typeof existing.focus === "function") {
            return existing.focus();
          }
          return existing;
        }
        // Only open a new window if NO Relay window is currently open
        if (self.clients.openWindow) {
          return self.clients.openWindow(threadId ? `/?thread=${encodeURIComponent(threadId)}` : "/");
        }
        return null;
      })
  );
});

self.addEventListener("fetch", (event) => {
  // Always serve live network responses (never stale cache), while satisfying PWA installability checks
  if (event.request.method !== "GET") return;
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/ws")) return;
  event.respondWith(fetch(event.request));
});
