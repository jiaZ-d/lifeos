import React, { useEffect, useState } from 'react'
import { api } from '../api.js'

const url = '/api/goals/next-week'
const labels = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']

export default function WeeklyPlan({ week, reload, onSelect }) {
  const [plan, setPlan] = useState(null)
  const [items, setItems] = useState(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    let active = true
    setError('')
    setPlan(null)
    api.get(url).then(result => {
      if (active) setPlan(result)
    }).catch(e => { if (active) setError(e.message) })
    return () => { active = false }
  }, [week, revision])

  function edit(id, patch) {
    setItems(current => current.map(item => item.goal_id === id ? { ...item, ...patch } : item))
  }

  const selected = items?.filter(i => i.selected) || []
  const days = plan?.days.map((day, index) => {
    const additions = selected.filter(i => i.date === day.date)
    const minutes = day.used + additions.reduce((sum, item) => sum + Number(item.minutes), 0)
    return { ...day, label: labels[index], minutes, count: day.count + additions.length,
      over: additions.length > 0 && plan.limit != null && minutes > plan.limit }
  }) || []
  const over = days.find(day => day.over)

  async function confirm(event) {
    event.preventDefault()
    if (busy || over || !selected.length) return
    setBusy(true)
    setError('')
    try {
      const result = await api.post(url, {
        start: plan.start,
        items: selected.map(({ goal_id, task_id, title, date, minutes }) =>
          ({ goal_id, task_id, title: title.trim(), date, minutes: Number(minutes) })),
      })
      setItems(null)
      setMessage(`已加入下周待办 ${result.created.length} 项，到当天会在「今日」显示。`)
      await reload()
    } catch (e) {
      setError(e.message)
    } finally {
      setBusy(false)
    }
  }

  return <section className="week-plan form-stack" aria-label="下周计划">
    {message && <div role="status">{message}</div>}
    {error && <div role="alert">{error} <button className="text-button" type="button" onClick={() => {
      setItems(null)
      setRevision(n => n + 1)
    }}>重新读取</button></div>}
    {!plan && !error && <small>正在核对下周安排…</small>}
    {plan && <>
      {plan.risks.map(risk => <div key={risk.goal_id} className="week-risk">
        <button type="button" className="text-button" onClick={() => onSelect(risk.goal_id)}>{risk.goal}</button>
        {risk.stalled && <span>连续 7 天没有进展，建议缩小下一步或调整期限。</span>}
        {risk.postponed.map((a, index) => <div key={index}>「{a.title}」已顺延 {a.times} 次。可在「今日」缩小这一步。</div>)}
      </div>)}
      <div className="section-heading">
        <h3>下周计划 · {plan.start.slice(5)} 至 {plan.end.slice(5)}</h3>
        {!items && plan.suggestions.length > 0 && <button type="button" disabled={busy} onClick={() => {
          setMessage('')
          setItems(plan.suggestions.map(item => ({ ...item, selected: true })))
        }}>生成下周计划</button>}
      </div>
      <small className="muted">{plan.load.count ? `根据近期完成量，每天建议 ${plan.load.count} 项。` : '历史样本不足，先按每天 1 项建议。'}
        每个目标最多新增一步，优先处理停滞、顺延和落后的目标。{plan.limit == null ? '未设时间上限。' : `每日预算 ${plan.limit} 分钟。`}确认前不会写入待办。</small>
      <div className="week-days">
        {days.map(day => <div key={day.date} className={day.over ? 'is-over' : ''}>
          <small>{day.label} · {day.date.slice(5)}</small>
          <strong>{day.count} 项</strong>
          <small>{day.minutes} 分钟</small>
        </div>)}
      </div>
      {plan.existing.length > 0 && <div className="week-existing">
        <strong>已有安排</strong>
        {plan.existing.map((item, i) => <div key={i}>{item.date.slice(5)} · {item.title} · {item.minutes ? item.minutes + ' 分钟' : '未计时'}</div>)}
      </div>}
      {plan.skipped > 0 && <small>有 {plan.skipped} 项超过建议数量或剩余时间，未排入下周。</small>}
      {!plan.suggestions.length && <small>暂时没有可新增的安排。</small>}
      {items && <form className="form-stack" onSubmit={confirm}>
        {items.map(item => <div className="week-item" key={item.goal_id}>
          <label className="week-choice"><input type="checkbox" disabled={busy} checked={item.selected}
            onChange={e => edit(item.goal_id, { selected: e.target.checked })} />
            <strong>{item.goal}</strong><small className="muted">{item.reason}</small></label>
          <input aria-label={item.goal + '的待办'} disabled={!item.selected || busy} value={item.title}
            required maxLength={256} onChange={e => edit(item.goal_id, { title: e.target.value })} />
          <select aria-label={item.goal + '的日期'} disabled={!item.selected || busy} value={item.date}
            onChange={e => edit(item.goal_id, { date: e.target.value })}>
            {days.map(day => <option key={day.date} value={day.date}>{day.label} {day.date.slice(5)}</option>)}
          </select>
          <label><input type="number" min="1" max="240" aria-label={item.goal + '的分钟数'} required
            value={item.minutes} disabled={!item.selected || busy}
            onChange={e => edit(item.goal_id, { minutes: e.target.value })} /> 分钟</label>
        </div>)}
        {over && <span role="alert">{over.label}超出预算 {over.minutes - plan.limit} 分钟，请调整日期或时长。</span>}
        <div className="row">
          <button disabled={busy || !!over || !selected.length || selected.some(item => !item.title.trim())}>
            确认加入下周 · {selected.length} 项
          </button>
          <button type="button" disabled={busy} className="ghost" onClick={() => { setItems(null); setError('') }}>取消</button>
        </div>
      </form>}
    </>}
  </section>
}
