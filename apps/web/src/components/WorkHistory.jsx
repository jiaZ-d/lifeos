import React, { useEffect, useId, useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../api.js'
import { localDate } from '../lib/format.js'
import { Overlay } from './Modal.jsx'
import DateInput from './DateInput.jsx'

function Sessions({ action, close, onSaved }) {
  const id = useId()
  const [data, setData] = useState(null)
  const [editing, setEditing] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const url = '/api/actions/' + action.id + '/sessions'
  useEffect(() => {
    let active = true
    api.get(url).then(result => { if (active) setData(result) })
      .catch(e => { if (active) setError(e.message) })
    return () => { active = false }
  }, [url, retry])

  async function save(event) {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await api.put(url + '/' + editing.id, {
        version: data.version, minutes: editing.remove ? null : Number(editing.minutes),
        day: editing.day, note: editing.note?.trim() || null,
      })
      close()
      onSaved()
    } catch (e) {
      setError(e.message)
      setBusy(false)
    }
  }
  return <Overlay width={470} onClose={() => !busy && close()} labelledBy={id}>
    <div className="section-heading">
      <h2 className="modal-title" id={id}>分段用时</h2>
      <button className="ghost" disabled={busy} onClick={close}>关闭</button>
    </div>
    <strong className="plan-source">{action.title}</strong>
    {error && <div role="alert" className="notice error">{error}
      <button className="text-button" disabled={busy} onClick={() => {
        setEditing(null); setData(null); setError(''); setRetry(n => n + 1)
      }}>重新读取</button>
    </div>}
    {data && !editing && <>
      <div className="muted">累计 {data.total || 0} 分钟，共 {data.items.length} 段。按实际投入日期统计。</div>
      <div className="plan-scroll">
        {data.items.map(row => <div className="session-line" key={row.id}>
          <div className="row">
            <time>{row.day}</time><strong>{row.minutes} 分钟</strong>
            <button className="text-button" onClick={() => setEditing(row)}>修改</button>
          </div>
          {row.note && <small className="muted">{row.note}</small>}
        </div>)}
      </div>
    </>}
    {editing && <form className="form-stack" onSubmit={save}>
      {editing.remove ? <div>确认删除 {editing.day} 记录的 {editing.minutes} 分钟？其他记录和待办状态会保留。</div> : <>
        <label className="field">投入日期
          <DateInput required max={localDate()} value={editing.day} onChange={e => setEditing({ ...editing, day: e.target.value })} />
        </label>
        <label className="field">本段分钟数
          <input type="number" required min="1" max="1440" value={editing.minutes}
            onChange={e => setEditing({ ...editing, minutes: e.target.value })} />
        </label>
        <label className="field">续做提示
          <input maxLength={256} value={editing.note || ''} onChange={e => setEditing({ ...editing, note: e.target.value })} />
        </label>
      </>}
      <div className="modal-actions row">
        {!editing.remove && <button type="button" className="text-button destructive" disabled={busy}
          onClick={() => setEditing({ ...data.items.find(s => s.id === editing.id), remove: true })}>删除本段</button>}
        <button type="button" className="ghost" disabled={busy} onClick={() => setEditing(null)}>取消</button>
        <button disabled={busy} className={editing.remove ? 'danger' : ''}>{editing.remove ? '确认删除' : '保存本段'}</button>
      </div>
    </form>}
  </Overlay>
}

export default function WorkHistory({ action, disabled, onSaved, completed = false }) {
  const [open, setOpen] = useState(false)
  if (!action.recorded_minutes) return null
  return <>
    <button type="button" className="text-button actual-time" title="查看和更正分段用时"
      disabled={disabled} onClick={() => setOpen(true)}>
      {completed ? '实际' : '已记'} {action.recorded_minutes} 分钟
    </button>
    {open && createPortal(<Sessions action={action} onSaved={onSaved} close={() => setOpen(false)} />, document.body)}
  </>
}
