import React, { useEffect, useState } from 'react'
import { Check } from './Field.jsx'
import { api } from '../api.js'

const url = '/api/goals/next-week'
const labels = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']

export default function WeeklyPlan({ week, reload, onSelect }) {
  const [plan, setPlan] = useState(null)
  const [items, setItems] = useState(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const [adaptive, setAdaptive] = useState(true)
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    let active = true
    setError('')
    setPlan(null)
    api.get(url + '?adaptive=' + adaptive).then(result => {
      if (active) setPlan(result)
    }).catch(e => { if (active) setError(e.message) })
    return () => { active = false }
  }, [week, revision, adaptive])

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
        start: plan.start, adaptive: plan.adaptive,
        items: selected.map(({ goal_id, task_id, title, date, minutes, suggested, suggested_date }) =>
          ({ goal_id, task_id, title: title.trim(), date, minutes: Number(minutes), suggested_minutes: suggested, suggested_date })),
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
        {risk.effort && <p>近 4 周有 {risk.effort.weeks} 周记录了用时，共 {risk.effort.minutes} 分钟，周进度变化不足 1 个百分点。可先核对进度，再调整下一步。</p>}
        {risk.stalled && <span>连续 7 天没有进展，建议缩小下一步或调整期限。</span>}
        {risk.postponed.map((a, index) => <div key={index}>「{a.title}」已顺延 {a.times} 次。可在「今日」缩小这一步。</div>)}
      </div>)}
      <div className="section-heading">
        <h3>下周计划 · {plan.start.slice(5)} 至 {plan.end.slice(5)}</h3>
        {!items && plan.suggestions.length > 0 && <button type="button" disabled={busy} onClick={() => {
          setMessage('')
          setItems(plan.suggestions.map(item => ({
            ...item, suggested: item.minutes, suggested_date: item.date, selected: item.preselected === true,
          })))
        }}>生成下周计划</button>}
      </div>
      <Check label="根据近 8 周记录调整草案" checked={adaptive} disabled={busy || !!items}
        onChange={e => { setAdaptive(e.target.checked); setMessage('') }} />
      <small className="muted">
        {adaptive && '同一星期几有至少 3 个完成日时，按当天完成量建议项数。记录完整的日期满 3 天后，优先安排在用时充足的日子。'}
        {adaptive ? '样本不足时' : '按基础规则'}每天建议 {plan.load.count || 1} 项。
        {plan.limit == null ? '未设时间上限。' : '每日预算 ' + plan.limit + ' 分钟。'}
        最多预选两个目标，已有未处理待办的目标由你勾选。确认前不会新增待办。
      </small>
      <div className="week-days">
        {days.map(day => <div key={day.date} className={day.over ? 'is-over' : ''}>
          <small>{day.label} · {day.date.slice(5)}</small>
          <strong>{day.count} 项</strong>
          <small>{day.minutes} 分钟</small>
          {adaptive && <small className="day-capacity">建议 {day.capacity.count} 项
            {day.capacity.minutes != null && ' · 约 ' + day.capacity.minutes + ' 分钟'}</small>}
        </div>)}
      </div>
      {adaptive && days.some(d => d.capacity.days >= 3) && <details className="week-evidence">
        <summary>查看建议依据</summary>
        {days.filter(d => d.capacity.days >= 3).map(d => <p key={d.date}>{d.label}有 {d.capacity.days} 个完成日，
          其中 {d.capacity.recorded} 天完整记录了用时。</p>)}
        <p>项数和用时都取中位数。用时仅供参考，手动设置的预算仍是上限。</p>
      </details>}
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
          {item.calibration && <small className="muted week-calibration">
            原估 {item.calibration.base} 分钟，同目标 {item.calibration.days} 天的相近任务通常用时 {item.calibration.typical} 分钟。
            建议 {item.suggested} 分钟，最多调整到原估的两倍，最少保留一半。
          </small>}
          <input aria-label={item.goal + '的待办'} disabled={!item.selected || busy} value={item.title}
            required maxLength={256} onChange={e => edit(item.goal_id, { title: e.target.value })} />
          {item.suggested_date !== item.date && <small className="muted week-calibration">原建议 {item.suggested_date}，确认后按所选日期安排。</small>}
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
