import React, { useEffect, useId, useState } from 'react'
import { api } from '../api.js'
import { Overlay } from './Modal.jsx'

const URL = '/api/today/plan-preview'
const sourceLabel = { rules: '本机计算', ai: 'AI 建议', mixed: 'AI 与本机建议', fallback: '已保留本机建议' }

export default function DailyProposal({ close, applied }) {
  const id = useId()
  const [draft, setDraft] = useState(null)
  const [rows, setRows] = useState([])
  const [busy, setBusy] = useState('load')
  const [error, setError] = useState('')
  const [stale, setStale] = useState(false)
  const [retry, setRetry] = useState(0)
  const [uncertain, setUncertain] = useState(false)

  function show(result) {
    setDraft(result)
    setRows(result.items.map((row, index) => ({ ...row, checked: index === 0 })))
    setStale(false)
    setError('')
  }
  useEffect(() => {
    let live = true
    setBusy('load')
    api.get(URL).then(result => { if (live) show(result) })
      .catch(e => { if (live) setError(e.message) })
      .finally(() => { if (live) setBusy('') })
    return () => { live = false }
  }, [retry])

  const checked = rows.filter(row => row.checked)
  const total = checked.reduce((sum, row) => sum + Number(row.minutes), 0)
  const remaining = draft?.budget.remaining
  const over = remaining != null && total > remaining
  const saving = busy === 'save'
  const locked = !!busy || stale || uncertain
  const fresh = draft?.origin === 'rules' && rows.every((row, i) => row.checked === (i === 0) &&
    row.title === draft.items[i].title && Number(row.minutes) === draft.items[i].minutes)
  const sent = draft?.candidates.filter(slot => !slot.calibration) || []
  function change(index, patch) {
    setRows(items => items.map((item, n) => n === index ? { ...item, ...patch } : item))
  }

  async function submit(event, suggest = false) {
    event.preventDefault()
    if (busy || !draft || stale) return
    setBusy(suggest ? 'suggest' : 'save')
    setError('')
    try {
      const body = { ticket: draft.ticket }
      if (suggest) {
        show(await api.post(URL + '/suggest', body))
      } else {
        body.items = checked.map(({ position, title, minutes }) => ({ position, title: title.trim(), minutes: Number(minutes) }))
        const batch = await api.post(URL + '/confirm', body)
        if (batch.batch_key !== draft.batch_key) throw new Error('没有收到本批回执。')
        applied(batch)
      }
    } catch (e) {
      const unknown = !suggest && (!e.status || e.status >= 500)
      setUncertain(unknown)
      setError(e.message + (unknown ? ' 请重试同一批次，或在调整记录里核对。' : ''))
      setStale(e.status === 409)
    } finally {
      setBusy('')
    }
  }

  return <Overlay width={640} labelledBy={id} onClose={() => !saving && close()}>
    <div className="section-heading">
      <h2 id={id} className="modal-title">从计划挑选</h2>
      {draft && <span className="badge">{sourceLabel[draft.origin]}</span>}
    </div>
    {error && <div className="notice error" role="alert">{error}</div>}
    {(stale || (!draft && error)) && <button className="ghost" disabled={!!busy} onClick={() => setRetry(n => n + 1)}>
      {draft ? '重新预览并重置编辑' : '重试'}
    </button>}
    {busy === 'load' && <div role="status">正在核对今日预算和已有安排…</div>}
    <form className="plan-edit" onSubmit={submit}>
      <div className="plan-scroll">
        {draft && <>
          {!rows.length && <p>{draft.skipped_budget ? '剩余预算不足。可调整每日时间预算，或手动添加待办。' :
            '暂无未排任务。已完成、暂停或已有安排的任务会自动跳过。'}</p>}
          {rows.length > 0 && <p className="muted">{rows.length > 1 && '默认只选第一项，可按需多选。'}完成后，原任务仍可继续。{remaining != null && '今日还可排 ' + remaining + ' 分钟。'}</p>}
          {draft.skipped_budget > 0 && <p className="muted">有 {draft.skipped_budget} 项超出剩余预算，已跳过。</p>}
          {rows.map((row, i) => {
            const slot = draft.candidates[i]
            return <div className={'proposal-row' + (row.checked ? ' selected' : '')} key={slot.task_id}>
              <label className="check">
                <input type="checkbox" checked={row.checked} disabled={locked} onChange={e => change(i, { checked: e.target.checked })} />
                <span className="grow">{slot.goal_title && slot.goal_title + ' · '}{slot.title}</span>
                {row.source === 'ai' && <span className="badge">AI</span>}
              </label>
              <textarea rows={1} aria-label={'第 ' + (i + 1) + ' 项标题'} value={row.title} disabled={locked || !row.checked}
                required maxLength={256} onChange={e => change(i, { title: e.target.value })} />
              <div className="proposal-options">
                <label>预计 <input type="number" aria-label={'第 ' + (i + 1) + ' 项分钟'} min="1" max="240" required
                  value={row.minutes} disabled={locked || !row.checked} onChange={e => change(i, { minutes: e.target.value })} /> 分钟</label>
              </div>
              <small className="muted proposal-detail">{slot.reason} · 原估 {slot.minutes} 分钟</small>
            </div>
          })}
          {fresh && sent.length > 0 && !stale && !uncertain && <details className="proposal-ai">
            <summary>试用 AI 建议</summary>
            <p>仅向已配置的模型发送 {sent.length} 个未经用时校准的任务标题。你可以再编辑，确认时不会重新生成。</p>
            <button type="button" className="ghost" disabled={!!busy} onClick={e => submit(e, true)}>
              {busy === 'suggest' ? '正在生成…' : '发送标题并预览'}
            </button>
          </details>}
          {draft.origin === 'fallback' && <p role="status">未取得符合预算的有效 AI 建议，已保留本机预览。</p>}
        </>}
      </div>
      <div className="section-heading plan-confirm">
        {rows.length > 0 && <span role="status">{over ? '超出预算 ' + (total - remaining) + ' 分钟' :
          '已选 ' + checked.length + ' 项 · ' + total + ' 分钟'}</span>}
        <div className="row">
          <button type="button" className="ghost" onClick={close} disabled={saving}>取消</button>
          {rows.length > 0 && <button disabled={!!busy || stale || over || !checked.length || checked.some(r => !r.title.trim())}>
            {saving ? '正在保存…' : uncertain ? '重试本批' : '确认加入今日'}
          </button>}
        </div>
      </div>
    </form>
  </Overlay>
}
