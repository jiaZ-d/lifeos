// One key per capture. Service outages and writes from another tab cannot replace the entire inbox.
import { newId, readDraft, writeDraft } from './drafts.js'

const lastSession = 'lifeos:verified-tab'
const changed = 'lifeos:inbox-change'

export function rememberAccount({ user_id, created_at }) {
  try { sessionStorage.setItem(lastSession, JSON.stringify({ user_id, created_at })) } catch { /* optional */ }
}

export function previousAccount() {
  try {
    const owner = JSON.parse(sessionStorage.getItem(lastSession))
    return owner?.user_id && owner?.created_at ? owner : null
  } catch { return null }
}

function prefix(account) {
  return 'lifeos:inbox:v1:' + account.user_id + ':' + account.created_at + ':'
}

function notify() {
  window.dispatchEvent(new Event(changed))
}

export function stage(account, text) {
  if (!account || !text.trim() || text.length > 256) return false
  const id = newId()
  const key = prefix(account) + id
  if (!writeDraft(key, { id, text: text.trim() })) return false
  notify()
  return true
}

export function listInbox(account) {
  try {
    return Object.keys(localStorage).filter(k => k.startsWith(prefix(account)))
      .map(key => readDraft(key, null)).filter(row => /^[a-f0-9]{32}$/.test(row?.id) && typeof row?.text === 'string')
      .sort((a, b) => b.savedAt - a.savedAt)
  } catch { return [] }
}

export function removeItem(account, item) {
  if (!writeDraft(prefix(account) + item.id, null)) throw new Error('无法清理浏览器暂存，请稍后重试。')
  notify()
}

export function watchInbox(account, listener) {
  const refresh = event => {
    if (event.type === changed || !event.key || event.key.startsWith(prefix(account))) listener()
  }
  window.addEventListener('storage', refresh)
  window.addEventListener(changed, refresh)
  return () => {
    window.removeEventListener('storage', refresh)
    window.removeEventListener(changed, refresh)
  }
}
