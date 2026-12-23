import React, { useState } from 'react'
import { api } from '../api.js'

export default function PlanBudget({ budget, recommendation, busy, run }) {
  const [minutes, setMinutes] = useState(budget.limit ?? '')
  const [selection, setSelection] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const limit = minutes === '' ? null : Number(minutes)
  const dirty = limit !== budget.limit
  const over = budget.limit != null && budget.used > budget.limit

  async function preview() {
    setLoading(true)
    setError('')
    setSelection(null)
    try {
      setSelection(await api.get('/api/today/plan-preview'))
    } catch (e) {
      setError(e.message)
    } finally {
      setLoading(false)
    }
  }

  function save(event) {
    event.preventDefault()
    run(async () => {
      await api.put('/api/today/budget', { minutes: limit })
      return '每日预算已保存，已有待办会保留。'
    })
  }

  return <details className="plan-budget">
    <summary>每日时间预算 · {budget.limit == null ? `不限，已安排 ${budget.used} 分钟`
      : `${budget.used} / ${budget.limit} 分钟`}
      {budget.limit != null && <span className={over ? 'badge warn' : 'muted'}>
        {over ? `超出 ${budget.used - budget.limit} 分钟` : `剩余 ${budget.remaining} 分钟`}
      </span>}
    </summary>
    <div className="form-stack">
      {recommendation && <div className="panel-soft">
        {recommendation.count ? <>
          <strong>建议每天安排 {recommendation.count} 项{recommendation.minutes ? ` · ${recommendation.minutes} 分钟` : ''}</strong>
          <small className="muted">近 14 个完整自然日中有 {recommendation.days} 天完成了待办，按每天完成数的中位数建议，最多 5 项。
            {recommendation.basis === 'actual'
              ? '时长取 ' + recommendation.recorded_days + ' 个完整记录日的实际用时中位数。'
              : recommendation.minutes
                ? '完整记录用时的天数不足 3 天，暂按 ' + recommendation.timed_days + ' 天已完成待办的预计用时中位数建议。'
                : '计时样本不足 3 天，暂不建议分钟数。'}</small>
          {recommendation.minutes != null && limit !== recommendation.minutes &&
            <button type="button" className="text-button" disabled={busy} onClick={() => {
              setMinutes(recommendation.minutes)
              setSelection(null)
            }}>填入建议时长</button>}
        </> : <small className="muted">近 14 天有 {recommendation.days} 天完成待办，满 3 天后会根据你的记录推荐每日任务量。</small>}
      </div>}
      <form className="row" onSubmit={save}>
        <label>每天 <input type="number" aria-label="每日时间预算（分钟）" min="0" max="1440"
          placeholder="不限" value={minutes} onChange={e => { setMinutes(e.target.value); setSelection(null) }} /> 分钟</label>
        <button disabled={busy || !dirty}>保存预算</button>
        <button type="button" className="ghost" onClick={preview} disabled={dirty || busy || loading}>
          {loading ? '正在计算…' : '排程预览'}
        </button>
      </form>
      <small className="muted">留空不限，填 0 暂停新增排程。已完成和未完成待办都占用预算，未计时的 {budget.untimed} 项不扣分钟。手动添加不受限。</small>
      {error && <small role="alert">{error}</small>}
      {selection && !dirty && <div className="panel-soft">
        {selection.candidates.some(item => item.calibration) && <small className="muted">
          同目标相近待办在近 8 周有至少 3 天用时记录时，按每日用时中位数校准。校准后为原估的 0.5 至 2 倍。
        </small>}
        <strong>可加入今日 · {selection.candidates.length} 项</strong>
        {selection.candidates.map(item => <div className="row" key={item.task_id}>
          <div className="grow">{item.title}<br /><small className="muted">{item.reason}</small></div>
          <span>{item.minutes} 分钟</span>
        </div>)}
        {selection.skipped_budget > 0 && <small>有 {selection.skipped_budget} 项超出剩余预算，已跳过。</small>}
        <small className="muted">预览仅在本机计算。优先周任务、进行中和临近截止的任务，每次最多 5 项。点「从任务生成」时会重新核对预算。</small>
      </div>}
    </div>
  </details>
}
