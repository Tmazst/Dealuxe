const offlinePage = new URL('static/pwa/offline.html', self.registration.scope).href;
const cachePrefix = 'umshova-offline:' + self.registration.scope + ':';
const cacheName = cachePrefix + '1';
const audioCacheName = cachePrefix + 'audio-1';
const audioUrls = new Set([
    'static/audio/Sakura-Girl-Teddy-Bear_chosic.com_(chosic.com).ogg',
    'static/audio/teddy-bear-128k.mp3'
].map(path => new URL(path, self.registration.scope).href));
const pendingAudio = new Map();

function fetchAudioOnce(url, cache) {
    if (!pendingAudio.has(url)) {
        const pending = fetch(new Request(url, {cache: 'no-store', credentials: 'omit'}))
            .then(async response => {
                if (response.status !== 200) return null;
                const bytes = await response.arrayBuffer();
                const full = new Response(bytes, {
                    status: 200,
                    headers: {'Content-Type': response.headers.get('Content-Type') || 'application/octet-stream'}
                });
                try { await cache.put(url, full.clone()); }
                catch (error) { /* Playback still works if browser storage is full. */ }
                return full;
            }).finally(() => pendingAudio.delete(url));
        pendingAudio.set(url, pending);
    }
    return pendingAudio.get(url).then(response => response && response.clone());
}

async function audioResponse(request) {
    let full;
    try {
        const cache = await caches.open(audioCacheName);
        full = await cache.match(request.url) || await fetchAudioOnce(request.url, cache);
    } catch (error) {
        return fetch(request);
    }
    if (!full) return fetch(request);

    const range = request.headers.get('Range');
    if (!range) return full;
    const match = /^bytes=(\d*)-(\d*)$/.exec(range);
    if (!match || (!match[1] && !match[2])) return fetch(request);

    const bytes = await full.arrayBuffer();
    const total = bytes.byteLength;
    const start = match[1] ? Number(match[1]) : Math.max(0, total - Number(match[2]));
    const end = match[1] && match[2] ? Math.min(Number(match[2]), total - 1) : total - 1;
    if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start > end || start >= total) {
        return new Response(null, {status: 416, headers: {'Content-Range': `bytes */${total}`}});
    }
    return new Response(bytes.slice(start, end + 1), {
        status: 206,
        headers: {
            'Content-Type': full.headers.get('Content-Type') || 'application/octet-stream',
            'Content-Range': `bytes ${start}-${end}/${total}`,
            'Content-Length': String(end - start + 1),
            'Accept-Ranges': 'bytes'
        }
    });
}

function notificationUrl(value) {
    if (typeof value !== 'string') return null;
    const url = new URL(value, self.registration.scope);
    const gamePrefix = new URL('game/', self.registration.scope).href;
    const account = new URL('account', self.registration.scope).href;
    if (url.href === self.registration.scope || url.href === account ||
        url.href.startsWith(gamePrefix)) return url.href;
    return null;
}

self.addEventListener('push', event => {
    if (!event.data) return;
    let message;
    try {
        message = event.data.json();
    } catch (error) {
        return;
    }
    if (!message) return;
    const url = notificationUrl(message.url);
    if (!url || typeof message.body !== 'string') return;
    const type = message.type === 'refund' || message.type === 'announcement'
        ? message.type : 'match-chat';
    const title = {
        refund: 'uMshova reversal complete',
        announcement: 'uMshova Dealuxe',
        'match-chat': 'uMshova match chat'
    }[type];
    event.waitUntil(self.registration.showNotification(title, {
        body: message.body,
        tag: type + '-' + message.id,
        icon: new URL('static/pwa/festive-icon-192.png', self.registration.scope).href,
        data: {url}
    }));
});

self.addEventListener('notificationclick', event => {
    event.notification.close();
    const url = notificationUrl(event.notification.data && event.notification.data.url);
    if (!url) return;
    event.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(clients => {
        const match = clients.find(client => client.url === url);
        return match ? match.focus() : self.clients.openWindow(url);
    }));
});

self.addEventListener('install', event => {
    event.waitUntil(caches.open(cacheName).then(cache =>
        cache.add(new Request(offlinePage, { cache: 'reload', credentials: 'omit' }))
    ).then(() => self.skipWaiting()));
});

self.addEventListener('activate', event => {
    event.waitUntil(Promise.all([
        caches.keys().then(keys => Promise.all(
            keys.filter(key => key.startsWith(cachePrefix) &&
                key !== cacheName && key !== audioCacheName)
                .map(key => caches.delete(key))
        )),
        self.clients.claim()
    ]));
});

self.addEventListener('fetch', event => {
    const request = event.request;
    if (request.method === 'GET' && audioUrls.has(request.url)) {
        event.respondWith(audioResponse(request));
        return;
    }
    if (request.method !== 'GET' || request.mode !== 'navigate' ||
        !request.url.startsWith(self.registration.scope)) {
        return;
    }

    event.respondWith(fetch(request, { cache: 'no-cache' }).catch(() =>
        caches.open(cacheName)
            .then(cache => cache.match(offlinePage))
            .then(response => response || Response.error())
    ));
});
