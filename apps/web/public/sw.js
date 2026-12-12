/* LifeOS Service Worker：静态资源走缓存优先，API 永远直连网络。
   静态文件带内容哈希，命中缓存的响应一定可用；未命中或离线时直接失败由页面兜底。 */
const CACHE = 'lifeos-static-v1'

self.addEventListener('install', () => self.skipWaiting())

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const keys = await caches.keys()
    await Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key)))
    await self.clients.claim()
  })())
})

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url)
  if (event.request.method !== 'GET' || url.pathname.startsWith('/api/')) return
  event.respondWith((async () => {
    const cache = await caches.open(CACHE)
    const cached = await cache.match(event.request)
    const network = fetch(event.request).then((response) => {
      if (response.ok && url.origin === self.location.origin) {
        cache.put(event.request, response.clone())
      }
      return response
    }).catch(() => cached)
    return cached || network
  })())
})
