// Service Worker：快取 App 外殼（離線也能打開），API 一律走網路
const CACHE = 'lg-shell-v17';
const SHELL = ['/', '/style.css', '/app.js', '/charts.js', '/bodymap.js', '/icon.svg', '/manifest.webmanifest'];
self.addEventListener('install', (e) => e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting())));
self.addEventListener('activate', (e) => e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (url.pathname.startsWith('/api/') || e.request.method !== 'GET') return;
  // 網路優先（取得最新版），失敗才用快取
  e.respondWith(fetch(new Request(e.request.url, { cache: 'no-store', credentials: 'same-origin' })).then((r) => { const cp = r.clone(); caches.open(CACHE).then((c) => c.put(e.request, cp)); return r; })
    .catch(() => caches.match(e.request).then((r) => r || caches.match('/'))));
});
