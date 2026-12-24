// Shows a clear message when the Mac can't be reached. The message page is the
// only thing ever saved here: no financial data is kept for offline use.
const CACHE = "offline-v1";
const OFFLINE = "/static/offline.html";
const WAIT_MS = 12000;  // a sleeping Mac doesn't refuse, it just never answers

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.add(OFFLINE)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (e) => {
  if (e.request.mode !== "navigate") return;  // everything else goes straight to the Mac
  const tooSlow = new Promise((_, reject) => setTimeout(() => reject(new Error("no answer")), WAIT_MS));
  e.respondWith(Promise.race([fetch(e.request), tooSlow])
    // 502: Tailscale answered, but SpendMax isn't running behind it.
    .then((res) => (res.status === 502 ? caches.match(OFFLINE) : res), () => caches.match(OFFLINE)));
});
