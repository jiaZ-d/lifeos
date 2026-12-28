// Local, account-scoped drafts. Never put PINs, private records or files here.
export const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
  byte => byte.toString(16).padStart(2, '0')).join('')

// A duplicated tab can inherit sessionStorage. Reuse its id only on refresh/history navigation.
function tabId() {
  const id = newId()
  try {
    const saved = sessionStorage.getItem('lifeos:window')
    if (saved && performance.getEntriesByType('navigation')[0]?.type !== 'navigate') return saved
    sessionStorage.setItem('lifeos:window', id)
  } catch { /* A failed storage write is surfaced by the editor. */ }
  return id
}

const windowId = tabId()

export function draftKey(account, area) {
  return `lifeos:draft:v1:${account.user_id}:${account.created_at}:${windowId}:${area}`
}

export function isOtherDraft(key, candidate) {
  const suffix = key.slice(key.lastIndexOf(':'))
  const prefix = key.slice(0, -suffix.length - windowId.length)
  return candidate !== key && candidate?.length === key.length &&
    candidate.startsWith(prefix) && candidate.endsWith(suffix)
}

export function otherDrafts(key, preview) {
  try {
    return Object.keys(localStorage)
      .filter(k => isOtherDraft(key, k))
      .flatMap(key => {
        const data = readDraft(key, null)
        const label = preview(data)
        return typeof label === 'string' && label ? [{ key, data, label: label.slice(0, 48) }] : []
      })
      .sort((a, b) => (b.data.savedAt || 0) - (a.data.savedAt || 0))
  } catch {
    return []
  }
}

export function readDraft(key, fallback) {
  try {
    const raw = localStorage.getItem(key)
    return raw ? JSON.parse(raw) : fallback
  } catch {
    return fallback
  }
}

export function writeDraft(key, value) {
  try {
    if (value == null) localStorage.removeItem(key)
    else localStorage.setItem(key, JSON.stringify({ ...value, savedAt: Date.now() }))
    return true
  } catch {
    return false
  }
}
