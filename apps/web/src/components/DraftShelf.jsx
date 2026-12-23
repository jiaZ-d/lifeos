import React, { useEffect, useState } from 'react'
import { newId, otherDrafts, readDraft, writeDraft } from '../lib/drafts.js'

export default function DraftShelf({ storageKey }) {
  const [items, setItems] = useState(() => otherDrafts(storageKey))
  const [error, setError] = useState('')
  useEffect(() => {
    const refresh = () => setItems(otherDrafts(storageKey))
    window.addEventListener('storage', refresh)
    return () => window.removeEventListener('storage', refresh)
  }, [storageKey])

  const transfer = (key, remove) => {
    const data = readDraft(key, null)
    if (!data) return setItems(otherDrafts(storageKey))
    if (remove) {
      if (!window.confirm('删除这份本机草稿？已保存的内容不会受影响。')) return
      if (!writeDraft(key, null)) setError('无法删除本机草稿')
      setItems(otherDrafts(storageKey))
      return
    }
    if (data.form && !data.pendingId) data.requestId = newId()
    if (!writeDraft(storageKey, data)) return setError('本机空间不足，无法恢复草稿。')
    // Move the saved version. An open source tab still owns its own in-memory editor.
    writeDraft(key, null)
    window.location.reload()
  }

  if (!items.length) return null
  return <details className="card draft-shelf">
    <summary>恢复其他窗口的本机草稿（{items.length}）</summary>
    {error && <p role="alert">{error}</p>}
    {items.map(({ key, data }) => <div className="row" key={key}>
      <span className="grow">{data.tabs
        ? data.tabs.map(tab => tab.draft?.title || '无标题笔记').join('、').slice(0, 48)
        : (data.text || data.form?.title || data.form?.content || '无标题记录').slice(0, 48)}</span>
      {data.savedAt && <small>{new Date(data.savedAt).toLocaleString('zh-CN')}</small>}
      <button type="button" className="ghost" onClick={() => transfer(key, false)}>在此恢复</button>
      <button type="button" className="text-button destructive" onClick={() => transfer(key, true)}>删除草稿</button>
    </div>)}
  </details>
}
