// Service worker: cache the app shell so it opens instantly / offline.
// API calls always go to the network (live trading data must never be stale).
const CACHE = "tradebot-v10";
const SHELL = ["/", "/trading", "/us", "/portfolio", "/settings", "/manifest.webmanifest", "/icon.svg"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin) return; // API is cross-origin: untouched
  // Network first, fall back to cache.
  e.respondWith(
    fetch(req)
      .then((res) => {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(req, copy));
        return res;
      })
      .catch(() => caches.match(req).then((r) => r || caches.match("/")))
  );
});

// One message per closed trade, sent by the backend.
self.addEventListener("push", (e) => {
  let m = {};
  try { m = e.data.json(); } catch {}
  e.waitUntil(self.registration.showNotification(m.title || "TradeBot", {
    body: m.body || "", icon: "/icon-192.png", badge: "/badge-96.png", tag: m.tag, silent: !!m.silent, data: { url: m.url || "/" },
  }));
});

self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const url = new URL(e.notification.data?.url || "/", self.location.origin);
  if (url.origin !== self.location.origin) return;
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(async (tabs) => {
    for (const t of tabs) {
      try { const c = (await t.navigate(url.href)) || t; return await c.focus(); } catch {}
    }
    return self.clients.openWindow(url.href);
  }));
});
