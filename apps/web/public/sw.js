/* LifeOS Service Worker。
   只处理两类请求，其余一律不拦截（直接交给浏览器联网）：
   1. 页面导航（index.html）：网络优先。部署新版本后一打开就是新的，无需手动清缓存
   2. STATIC_PREFIXES 下的静态文件：缓存优先，后台更新
   接口（/api/、/mcp）的响应绝不能进这里的缓存：缓存按 URL 取值、不区分登录账户，
   既会让数据落后一次请求，也可能把上一个账户的响应交给下一个账户。
   所以这里用白名单而不是排除列表——新增静态目录要显式加进来。 */
const CACHE = 'lifeos-static-v5'
// 构建产物（带内容哈希）与笔记编辑器的静态文件；接口全部在 /api 与 /mcp 下，不会落在这些前缀里
const STATIC_PREFIXES = ['/assets/', '/vditor/']

self.addEventListener('install', () => self.skipWaiting())

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    // 换缓存名即清空旧缓存：v2 及更早的版本里混有接口响应
    const keys = await caches.keys()
    await Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key)))
    await self.clients.claim()
  })())
})

async function networkFirstNavigation(request) {
  try {
    // cache: 'no-cache' 每次都向服务器重新验证，浏览器自己的缓存不会留下旧页面
    const fresh = await fetch(request, { cache: 'no-cache' })
    if (fresh.ok && fresh.headers.get('Content-Type')?.startsWith('text/html')) {
      const copy = fresh.clone()
      // 写缓存失败不影响这次导航
      caches.open(CACHE).then((cache) => cache.put(request, copy)).catch(() => {})
    }
    return fresh
  } catch {
    const cached = await caches.match(request, { cacheName: CACHE })
    return cached || new Response('当前处于离线状态，重新联网后即可使用。', {
      status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' },
    })
  }
}

async function cacheFirstAsset(request) {
  const cache = await caches.open(CACHE)
  const cached = await cache.match(request)
  const network = fetch(request).then((response) => {
    if (response.ok) cache.put(request, response.clone())
    return response
  }).catch(() => cached)
  return cached || network
}

self.addEventListener('fetch', (event) => {
  const { request } = event
  if (request.method !== 'GET') return
  const url = new URL(request.url)
  if (url.origin !== self.location.origin) return
  // 直接打开附件或图片链接也是 navigate，必须在导航分支前排除接口。
  if (/^\/(api|mcp)(\/|$)/.test(url.pathname)) return
  if (request.mode === 'navigate') {
    event.respondWith(networkFirstNavigation(request))
  } else if (STATIC_PREFIXES.some((prefix) => url.pathname.startsWith(prefix))) {
    event.respondWith(cacheFirstAsset(request))
  }
  // 其它请求（包括 /api/、/mcp）：不调用 respondWith，交给浏览器正常联网
})
