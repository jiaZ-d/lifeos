import React, { useEffect, useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import { listInbox, previousAccount, removeItem, stage, watchInbox } from '../lib/inbox.js'
import { deferredDialog } from './Modal.jsx'

const Filing = deferredDialog(() => import('./InboxFiling.jsx'))
const labels = { action: '待办', entry: '记录', note: '笔记' }
const warning = '普通文本仅暂存在此浏览器，清除浏览器数据会丢失。请勿填写私密信息。'

// When a session cannot be revalidated, accept new text in the last verified tab only.
// No saved contents are displayed or sent until the account is verified again.
export function OfflineCapture() {
  const [text, setText] = useState('')
  const [message, setMessage] = useState('')
  const account = previousAccount()
  if (!account) return null
  return <form className="card form-stack" onSubmit={e => {
    e.preventDefault()
    const ok = stage(account, text)
    if (ok) setText('')
    setMessage(ok ? '已暂存。连接恢复后，用原账户在今日收件箱确认。' : '无法写入本机，请先复制保留。')
  }}>
    <strong>离线收件箱</strong>
    <div className="capture-line">
      <input aria-label="离线暂存内容" value={text} maxLength={256} onChange={e => setText(e.target.value)} />
      <button disabled={!text.trim()}>暂存本机</button>
    </div>
    <small className="muted">{warning}</small>
    {message && <span role="status">{message}</span>}
  </form>
}

export default function LocalInbox({ goals, active, reload }) {
  const account = useOutletContext()
  const [items, setItems] = useState(() => listInbox(account))
  const [selected, setSelected] = useState(null)
  const [notice, setNotice] = useState('')
  useEffect(() => {
    const refresh = () => setItems(listInbox(account))
    refresh()
    return watchInbox(account, refresh)
  }, [account])
  function saved(result) {
    setSelected(null)
    setNotice((result.replayed ? '上次已保存为' : '已保存为') + labels[result.kind] + (result.id ? '。' : '，原项目已删除。'))
    reload()
  }
  return <>
    {active && <small className="muted">{warning} 恢复连接后，需逐条确认才会写入本机数据库。</small>}
    {notice && <span role="status">{notice}</span>}
    {items.length > 0 && <details className="inbox-items" open={active || undefined}
      onToggle={event => { if (event.currentTarget.open) Filing.prepare() }}>
      <summary>本机收件箱 · {items.length} 条待整理</summary>
      {items.map(item => <div key={item.id} className="row inbox-item">
        <div className="grow">{item.text}<small className="muted">{new Date(item.savedAt).toLocaleString('zh-CN')}</small></div>
        <button type="button" className="ghost" onClick={() => setSelected(item)}>整理</button>
        <button type="button" className="text-button destructive" onClick={() => {
          if (!window.confirm('删除这条浏览器暂存？已写入数据库的内容不受影响。')) return
          try { removeItem(account, item) } catch (e) { setNotice(e.message) }
        }}>删除暂存</button>
      </div>)}
    </details>}
    {selected && <Filing labels={labels} account={account}
      goals={goals} item={selected} close={() => setSelected(null)} saved={saved} />}
  </>
}
