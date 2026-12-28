// API client with JWT auth header
let token = localStorage.getItem('lifeos_token') || ''

// token 与 Cookie 保持同步:<img> 等资源请求无法携带 Authorization 头,
// 图片等接口用 lifeos_token Cookie 兜底鉴权
function syncCookie(t) {
  if (t) document.cookie = `lifeos_token=${t}; path=/; SameSite=Strict; max-age=${7 * 24 * 3600}`
  else document.cookie = 'lifeos_token=; path=/; SameSite=Strict; max-age=0'
}

export function setToken(t) {
  try { sessionStorage.removeItem('lifeos:verified-tab') } catch { /* storage unavailable */ }
  token = t || ''
  if (t) localStorage.setItem('lifeos_token', t)
  else localStorage.removeItem('lifeos_token')
  syncCookie(token)
}

if (token) syncCookie(token)

export function getToken() {
  return token
}

async function request(method, url, body, isForm = false, binary = false, { signal, preview } = {}) {
  const headers = {}
  const requestToken = token
  if (requestToken) headers.Authorization = `Bearer ${requestToken}`
  if (preview) headers['X-LifeOS-Preview'] = preview
  if (body && !isForm) headers['Content-Type'] = 'application/json'
  const res = await fetch(url, {
    method,
    headers,
    signal,
    body: body ? (isForm ? body : JSON.stringify(body)) : undefined,
  })
  // PIN 校验也可能返回 401，只有登录凭证失效才清除会话。
  if (res.status === 401 && (url === '/api/auth/me' || res.headers.get('WWW-Authenticate') === 'Bearer')) {
    if (requestToken && requestToken === token && localStorage.getItem('lifeos_token') === requestToken) {
      setToken('')
      window.location.replace('/login')
    }
    throw new Error('未登录')
  }
  if (!res.ok) {
    let msg = `${res.status}`
    try {
      const data = await res.json()
      msg = Array.isArray(data.detail)
        ? data.detail.map((item) => item.msg).join('；')
        : data.detail || msg
    } catch {}
    const error = new Error(msg === 'Wrong PIN' ? 'PIN 不正确，请重试。' : msg)
    error.status = res.status
    error.headers = res.headers
    throw error
  }
  return binary ? res.blob() : res.json()
}

export const api = {
  download: async (url, name) => {
    const data = await request('GET', url, null, false, true)
    const file = URL.createObjectURL(data)
    const anchor = document.createElement('a')
    anchor.href = file
    anchor.download = name
    anchor.click()
    setTimeout(() => URL.revokeObjectURL(file), 30000)
  },
  get: (url, options) => request('GET', url, null, false, false, options),
  post: (url, body, options) => request('POST', url, body, false, false, options),
  putFile: (url, file, preview) => request('PUT', url, file, true, false, { preview }),
  put: (url, body) => request('PUT', url, body),
  del: (url, options) => request('DELETE', url, null, false, false, options),
  postForm: (url, formData) => request('POST', url, formData, true),
}
