import React, { useEffect, useState } from 'react'
import { isOtherDraft, otherDrafts, readDraft, writeDraft } from '../lib/drafts.js'

export default function DraftShelf({ storageKey, preview }) {
  const [items, setItems] = useState([])
  const [error, setError] = useState('')
  useEffect(() => {
    const refresh = (event) => {
      if (event.key == null || isOtherDraft(storageKey, event.key)) setItems(otherDrafts(storageKey, preview))
    }
    setItems(otherDrafts(storageKey, preview))
    setError('')
    window.addEventListener('storage', refresh)
    return () => window.removeEventListener('storage', refresh)
  }, [storageKey, preview])

  const transfer = (key, data, remove) => {
    if (remove && !window.confirm('删除这份本机草稿？已保存的内容不会受影响。')) return
    const unchanged = () => JSON.stringify(readDraft(key, null)) === JSON.stringify(data)
    if (!unchanged()) {
      setItems(otherDrafts(storageKey, preview))
      return setError('其他窗口已更新这份草稿，请核对最新内容。')
    }
    if (remove) {
      setError(writeDraft(key, null) ? '' : '无法删除本机草稿。')
      setItems(otherDrafts(storageKey, preview))
      return
    }
    if (readDraft(storageKey, null)) return setError('本窗口已有草稿，请先处理后再恢复。')
    // Keep submission ids across windows. The original save may have reached
    // the local server even when the editor never received its response.
    if (!writeDraft(storageKey, data)) return setError('无法写入本机存储，原草稿已保留。')
    if (unchanged()) writeDraft(key, null)
    window.location.reload()
  }

  if (!items.length) return error ? <p role="alert">{error}</p> : null
  return <details className="card draft-shelf">
    <summary>恢复其他窗口的本机草稿（{items.length}）</summary>
    {error && <p role="alert">{error}</p>}
    {items.map(({ key, data, label }) => <div className="row" key={key}>
      <span className="grow">{label}</span>
      {Number.isFinite(data.savedAt) && <small>{new Date(data.savedAt).toLocaleString('zh-CN')}</small>}
      <button type="button" className="ghost" onClick={() => transfer(key, data, false)}>在此恢复</button>
      <button type="button" className="text-button destructive" onClick={() => transfer(key, data, true)}>删除草稿</button>
    </div>)}
  </details>
}
