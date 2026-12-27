/* LifeOS Service Worker。
   只处理两类请求，其余一律不拦截（直接交给浏览器联网）：
   1. 页面导航（index.html）：网络优先。部署新版本后一打开就是新的，无需手动清缓存
   2. STATIC_PREFIXES 下的静态文件：缓存优先，编辑器资源后台更新
   接口（/api/、/mcp）的响应绝不能进这里的缓存：缓存按 URL 取值、不区分登录账户，
   既会让数据落后一次请求，也可能把上一个账户的响应交给下一个账户。
   所以这里用白名单而不是排除列表——新增静态目录要显式加进来。 */
const CACHE = 'lifeos-static-v9'
// 构建产物（带内容哈希）与笔记编辑器的静态文件；接口全部在 /api 与 /mcp 下，不会落在这些前缀里
const STATIC_PREFIXES = ['/assets/', '/vditor/']

// First use normally loads the page before installation. Warm just the public
// Vite entry and its static imports so that the first offline reload is usable.
async function installShell() {
  const cache = await caches.open(CACHE)
  const html = await fetch('/', { cache: 'no-cache', credentials: 'omit' })
  if (!html.ok || !html.headers.get('Content-Type')?.startsWith('text/html')) throw Error('Missing app shell')
  const markup = await html.clone().text()
  const imports = [...markup.matchAll(/(?:src|href)="(\/assets\/[a-zA-Z0-9._-]+\.(?:js|css))"/g)].map(m => m[1])
  if (!imports.some(name => name.endsWith('.js'))) throw Error('Missing app entry')
  await cache.addAll([...new Set(imports)])
  await cache.put('/', html)
  await self.skipWaiting()
}

self.addEventListener('install', event => event.waitUntil(installShell()))

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    // 换缓存名即清空旧缓存：v2 及更早的版本里混有接口响应
    const keys = await caches.keys()
    await Promise.all(keys.filter((key) => key.startsWith('lifeos-static-') && key !== CACHE).map((key) => caches.delete(key)))
    await self.clients.claim()
  })())
})

async function networkFirstNavigation(request) {
  try {
    // cache: 'no-cache' 每次都向服务器重新验证，浏览器自己的缓存不会留下旧页面
    const fresh = await fetch(request, { cache: 'no-cache' })
    if (fresh.status >= 500) throw Error('Service unavailable')
    if (fresh.ok && fresh.headers.get('Content-Type')?.startsWith('text/html') &&
        !new URL(request.url).pathname.includes('.')) {
      const copy = fresh.clone()
      // 只保存一个通用入口，不将访问过的目标 ID 和查询参数存入缓存键。
      caches.open(CACHE).then((cache) => cache.put('/', copy)).catch(() => {})
    }
    return fresh
  } catch {
    const cached = await caches.match('/', { cacheName: CACHE, ignoreVary: true })
    // 尚未打开过的路由分包可能没有缓存，离线时先回可用的首页。
    if (cached && !['/', '/login'].includes(new URL(request.url).pathname)) {
      return Response.redirect(new URL('/', request.url).href, 302)
    }
    return cached || new Response('当前处于离线状态，重新联网后即可使用。', {
      status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' },
    })
  }
}

async function cacheFirstAsset(request) {
  const cache = await caches.open(CACHE)
  // Only immutable, public, same-origin build assets. Preloading via cache.addAll
  // and browser module loads can carry different Origin headers (Vary: Origin).
  const built = new URL(request.url).pathname.startsWith('/assets/')
  const cached = await cache.match(request, { ignoreVary: built })
  if (cached && built) return cached
  const network = fetch(request).then((response) => {
    if (response.ok) cache.put(request, response.clone()).catch(() => {})
    return response
  }).catch(() => cached || Response.error())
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
