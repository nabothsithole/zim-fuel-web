/* Zimbabwe Fuel Pulse service worker.
   Network first, so prices are always fresh when online; falls back to the last
   saved copy when offline. Routing and place-lookup requests are never cached. */
const CACHE = 'zfp-v1';
const HOSTS = ['cdn.jsdelivr.net', 'fonts.googleapis.com', 'fonts.gstatic.com'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE)
    .then(c => c.addAll(['./', 'index.html', 'manifest.webmanifest', 'icon-192.png']))
    .then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  const same = url.origin === location.origin;
  if (!same && !HOSTS.includes(url.hostname)) return;
  const key = same ? url.origin + url.pathname : req;   // ignore the ?t= cache-buster
  e.respondWith(
    fetch(req).then(res => {
      if (res && (res.ok || res.type === 'opaque')){
        const copy = res.clone();
        caches.open(CACHE).then(c => c.put(key, copy));
      }
      return res;
    }).catch(() => caches.match(key).then(m => m || (req.mode === 'navigate' ? caches.match('index.html') : Response.error())))
  );
});
