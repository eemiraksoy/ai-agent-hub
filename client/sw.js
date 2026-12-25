self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const threadId = event.notification?.data?.thread_id || null;

  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then((clientList) => {
        // Prefer an already-open Relay window/tab and focus it instead of opening a duplicate!
        const origin = self.location.origin;
        const existing =
          clientList.find((c) => c.url && c.url.startsWith(origin) && c.focused) ||
          clientList.find((c) => c.url && c.url.startsWith(origin)) ||
          clientList[0];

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

self.addEventListener("fetch", () => {
  // Localhost daemon serves everything fresh with zero stale cache issues
});
