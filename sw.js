const CACHE = 'kandy-pool-v51';
const ASSETS = ['./', 'index.html', 'config.js', 'logo.jpg', 'icon-192.png', 'icon-512.png', 'manifest.json', 'qr-join.png', 'tiger-logo.png'];
self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(ASSETS)).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  if (e.request.method !== 'GET') return;
  const url = new URL(e.request.url);
  // App pages: network first so updates show, fall back to cache offline
  if (url.origin === location.origin) {
    e.respondWith(fetch(e.request).then(r => { const copy = r.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); return r; })
      .catch(() => caches.match(e.request).then(r => r || caches.match('index.html'))));
  } else if (['fonts.googleapis.com','fonts.gstatic.com','www.gstatic.com'].includes(url.hostname)) {
    // Fonts and Firebase library: cache first (never the live database)
    e.respondWith(caches.match(e.request).then(r => r || fetch(e.request).then(res => { const copy = res.clone(); caches.open(CACHE).then(c => c.put(e.request, copy)); return res; })));
  }
});
// Tapping a notification opens (or focuses) the app on the right screen and shows the message
self.addEventListener('notificationclick', e => {
  e.notification.close();
  const d = e.notification.data || {}, msg = {type: 'kandy-notif', body: e.notification.body || '', go: d.go || 'board'};
  const url = './?n=' + encodeURIComponent(msg.body) + '&go=' + encodeURIComponent(msg.go);
  e.waitUntil(self.clients.matchAll({type:'window', includeUncontrolled:true}).then(list => {
    for (const c of list) if ('focus' in c){ c.postMessage(msg); return c.focus(); }
    return self.clients.openWindow(url);
  }));
});

// Push notifications from the league (sent via Firebase Cloud Messaging)
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch(err){ d = {notification: {body: e.data && e.data.text()}}; }
  const n = d.notification || {}, data = d.data || {};
  const title = n.title || data.title || 'Kandy Pool League';
  const body = n.body || data.body || '';
  e.waitUntil(self.registration.showNotification(title, {body, icon: 'icon-192.png', badge: 'icon-192.png', tag: data.tag || 'kandy-pos', data: {url: data.url || './', go: data.go || 'board'}}));
});
