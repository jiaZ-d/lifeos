/* LifeOS Service Worker：
   - 页面导航（HTML）网络优先：部署后浏览器一打开就是新版本，无需手动清缓存
   - /assets/ 带内容哈希的静态文件缓存优先（不可变，命中即用，后台更新缓存）
   - API 永远直连网络。 */
const CACHE = 'lifeos-static-v2'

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
  if (event.request.method !== 'GET' || url.origin !== self.location.origin) return
  // 页面导航与 HTML：网络优先，离线时才回退缓存
  if (event.request.mode === 'navigate'
    || (event.request.headers.get('accept') || '').includes('text/html')) {
    event.respondWith((async () => {
      try {
        const fresh = await fetch(event.request)
        const cache = await caches.open(CACHE)
        cache.put(event.request, fresh.clone())
        return fresh
      } catch {
        const cached = await caches.match(event.request)
        return cached || new Response('当前处于离线状态，重新联网后即可使用。', {
          status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' },
        })
      }
    })())
    return
  }
  // 其余静态资源：缓存优先，后台静默更新
  event.respondWith((async () => {
    const cache = await caches.open(CACHE)
    const cached = await cache.match(event.request)
    const network = fetch(event.request).then((response) => {
      if (response.ok) cache.put(event.request, response.clone())
      return response
    }).catch(() => cached)
    return cached || network
  })())
})
