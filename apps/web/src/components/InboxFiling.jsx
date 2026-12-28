import React, { useEffect, useId, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { CATEGORIES, localDate } from '../lib/format.js'
import { listInbox, removeItem } from '../lib/inbox.js'
import { GoalField } from './GoalLinks.jsx'
import { DialogFrame } from './Modal.jsx'
import DateInput from './DateInput.jsx'

export default function InboxFiling({ labels, account, item, goals, close, saved }) {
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
  const [attempt, setAttempt] = useState(0)
  const selected = folders?.find(row => row.id === Number(folder))
  useEffect(() => {
    if (kind !== 'note') return
    const request = new AbortController()
    setFolders(null)
    setFolder('')
    api.get('/api/knowledge/folders', { signal: request.signal }).then(rows => {
      if (!request.signal.aborted) setFolders(rows)
    }).catch(() => {
      if (!request.signal.aborted) setError('无法读取笔记本，请检查服务连接。')
    })
    return () => request.abort()
  }, [kind, attempt])
  async function confirm(e) {
    e.preventDefault()
    if (busy || (kind === 'note' && !selected)) return
    setBusy(true)
    setError('')
    try {
      if (!listInbox(account).some(row => row.id === item.id && row.text === item.text)) {
        throw new Error('此项已在其他窗口处理，请关闭窗口核对。')
      }
      const result = await api.post('/api/inbox/confirm', {
        owner: account.user_id, account_created_at: account.created_at, request_id: item.id,
        text: item.text, kind, goal_id: goal,
        ...(kind === 'entry' ? { category } : kind === 'action' ? { date, minutes: Number(minutes) }
          : { folder_id: selected.id, expected_folder_created_at: selected.created_at }),
      })
      if (result.request_id !== item.id) throw new Error('没有收到本次保存的回执，已保留暂存。')
      removeItem(account, item)
      saved(result)
    } catch (e) {
      if (e.status === 412 && kind === 'note') setAttempt(value => value + 1)
      setError(e.message === 'Failed to fetch' ? '服务暂时不可用，已保留暂存，稍后可重试。' : e.message)
      setBusy(false)
    }
  }
  return <DialogFrame onClose={() => !busy && close()} labelledBy={id} width={460}>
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
      </div> : <label className="field">笔记本
        <select required value={folder} disabled={!folders || busy}
          onChange={e => { setFolder(e.target.value); setError('') }}>
          <option value="">{folders ? '请选择笔记本' : error ? '请重新读取笔记本' : '正在读取笔记本…'}</option>
          {folders?.map(f => <option key={f.id} value={f.id}>{f.domain} / {f.name}</option>)}
        </select>
        {folders && !folders.length && <Link className="inline-link" to="/knowledge">先创建笔记本 →</Link>}
      </label>}
      <GoalField goals={goals} value={goal} onChange={setGoal} disabled={busy} />
      {error && <p className="notice error" role="alert">{error}
        {kind === 'note' && !folders && <button className="text-button" type="button"
          onClick={() => { setError(''); setAttempt(value => value + 1) }}>重新读取笔记本</button>}
      </p>}
      <div className="modal-actions">
        <button className="ghost" type="button" disabled={busy} onClick={close}>取消</button>
        <button disabled={busy || (kind === 'note' && !selected)}>确认保存为{labels[kind]}</button>
      </div>
    </form>
  </DialogFrame>
}
