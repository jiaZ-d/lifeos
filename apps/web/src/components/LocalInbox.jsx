import React, { useEffect, useId, useState } from 'react'
import { Link, useOutletContext } from 'react-router-dom'
import { api } from '../api.js'
import { CATEGORIES, localDate } from '../lib/format.js'
import { listInbox, previousAccount, removeItem, stage, watchInbox } from '../lib/inbox.js'
import { GoalField } from './GoalLinks.jsx'
import { Overlay } from './Modal.jsx'
import DateInput from './DateInput.jsx'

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

function Filing({ account, item, goals, close, saved }) {
  const id = useId()
  const [kind, setKind] = useState('entry')
  const [goal, setGoal] = useState(null)
  const [date, setDate] = useState(localDate())
  const [minutes, setMinutes] = useState('15')
  const [category, setCategory] = useState('routine')
  const [folder, setFolder] = useState('')
  const [folders, setFolders] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    if (kind !== 'note') return
    let active = true
    api.get('/api/knowledge/tree').then(tree => {
      if (active) setFolders(tree.flatMap(domain => domain.folders.map(f => ({
        id: f.id, label: domain.name + ' / ' + f.name,
      }))))
    }).catch(() => { if (active) setError('无法读取文件夹，请检查服务连接。') })
    return () => { active = false }
  }, [kind])
  async function confirm(e) {
    e.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    try {
      if (!listInbox(account).some(row => row.id === item.id && row.text === item.text)) {
        throw new Error('此项已在其他窗口处理，请关闭窗口核对。')
      }
      const result = await api.post('/api/inbox/confirm', {
        owner: account.user_id, account_created_at: account.created_at, request_id: item.id,
        text: item.text, kind, goal_id: goal,
        ...(kind === 'entry' ? { category } : kind === 'action' ? { date, minutes: Number(minutes) } : { folder_id: Number(folder) }),
      })
      if (result.request_id !== item.id) throw new Error('没有收到本次保存的回执，已保留暂存。')
      removeItem(account, item)
      saved(result)
    } catch (e) {
      setError(e.message === 'Failed to fetch' ? '服务暂时不可用，已保留暂存，稍后可重试。' : e.message)
      setBusy(false)
    }
  }
  return <Overlay onClose={() => !busy && close()} labelledBy={id} width={460}>
    <h2 className="modal-title" id={id}>整理收件箱</h2>
    <p className="plan-source">{item.text}</p>
    <form className="form-stack" onSubmit={confirm}>
      <label className="field">保存为
        <select value={kind} disabled={busy} onChange={e => { setKind(e.target.value); setError('') }}>
          <option value="entry">普通记录</option><option value="action">待办</option><option value="note">笔记</option>
        </select>
      </label>
      {kind === 'entry' ? <>
        <label className="field">记录分类
          <select value={category} onChange={e => setCategory(e.target.value)}>
            {CATEGORIES.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
          </select>
        </label>
        <small className="muted">以确认时间保存为普通记录，关闭单条 AI 授权。</small>
      </> : kind === 'action' ? <div className="focus-inputs">
        <label className="field">安排日期<DateInput required min={localDate()} value={date} onChange={e => setDate(e.target.value)} /></label>
        <label className="field">预计分钟<input required type="number" min="0" max="240" value={minutes}
          onChange={e => setMinutes(e.target.value)} /></label>
      </div> : <label className="field">笔记文件夹
        <select required value={folder} onChange={e => setFolder(e.target.value)}>
          <option value="">请选择文件夹</option>
          {folders?.map(f => <option key={f.id} value={f.id}>{f.label}</option>)}
        </select>
        {folders && !folders.length && <Link className="inline-link" to="/knowledge">先创建文件夹 →</Link>}
      </label>}
      <GoalField goals={goals} value={goal} onChange={setGoal} disabled={busy} />
      {error && <p className="notice error" role="alert">{error}</p>}
      <div className="modal-actions">
        <button className="ghost" type="button" disabled={busy} onClick={close}>取消</button>
        <button disabled={busy || (kind === 'note' && !folder)}>确认保存为{labels[kind]}</button>
      </div>
    </form>
  </Overlay>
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
    {items.length > 0 && <details className="inbox-items" open={active || undefined}>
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
    {selected && <Filing account={account} goals={goals} item={selected} close={() => setSelected(null)} saved={saved} />}
  </>
}
