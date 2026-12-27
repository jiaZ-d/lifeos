import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { ReviewEvidence, ReviewScope } from './ReviewEvidence.jsx'
import DateInput from './DateInput.jsx'
import { api } from '../api.js'

export function gapText(gap) {
  if (gap == null) return '未设期限'
  if (gap === 0) return '符合进度'
  return `${gap < 0 ? '落后' : '领先'} ${Math.abs(gap)} 个百分点`
}

function FollowUp({ report }) {
  if (!report || (!report.items.length && !report.pending)) return null
  const results = { done: '7 天内完成', late: '逾期完成', unfinished: '未完成', deleted: '待办已删除', unknown: '完成日期未知' }
  const signed = n => (n > 0 ? '+' : '') + n
  return <details className="review-outcomes">
    <summary>采纳后 7 天 · {report.rate == null ? '等待观察' : `按期完成 ${report.completed}/${report.items.length}（${report.rate}%）`}</summary>
    <small className="muted">统计近 30 天采纳且已满 7 天的建议，按当前待办状态和完成日期核算。采纳日算第 1 天，另有 {report.pending} 项观察中。</small>
    {report.items.map(item => <div key={item.day}>
      <div className="row"><time dateTime={item.day}>{item.day.slice(5)}</time>
        {item.source !== 'unknown' && <small>{item.source === 'ai' ? 'AI 建议' : '本地建议'}</small>}
        <span className="badge">{results[item.result]}</span>
      </div>
      <div>{item.title}</div>
      <small className="muted">{item.reason === 'missing' ? '缺少 7 天后的快照'
        : item.reason === 'changed' ? '期限或目标口径已调整，暂不比较'
        : <>{item.end.slice(5)} 较{item.baseline === 'decision' ? '采纳时' : '当日快照'}进度 {signed(item.change)} 个百分点
          {item.gap_change != null && `，相对计划 ${signed(item.gap_change)} 个百分点`}</>}
      </small>
    </div>)}
  </details>
}

function History({ history, today, followUp }) {
  const rows = [...history].reverse()
  const daysAgo = row => (Date.parse(today) - Date.parse(row.day)) / 86400000
  const accepted = rows.filter(r => r.decision === 'accepted' && daysAgo(r) < 7)
  const done = accepted.filter(r => r.action_status === 'done')
  return <div className="review-history">
    <strong>近 30 天进度</strong>
    <p className="muted">有快照的日期才会显示。近 7 天采纳 {accepted.length} 项，已完成 {done.length} 项。</p>
    <FollowUp report={followUp} />
    <div className="review-days" tabIndex={0} aria-label="进度快照，按日期倒序">
      {rows.map(r => <div key={r.day}>
        <div className="review-bar-row">
          <time dateTime={r.day}>{r.day.slice(5)}</time>
          <div className="progress">
            <div style={{ width: r.actual + '%' }} />
            {r.expected != null && <i style={{ left: r.expected + '%' }} />}
          </div>
          <span>{r.actual}%</span>
          <span>{r.expected == null ? '—' : r.expected + '%'}</span>
        </div>
        <small className="muted">{r.deadline && `当时截止日 ${r.deadline}  `}
          {r.decision === 'ignored' ? '已忽略建议' : r.decision === 'accepted'
            ? `${r.action_status === 'done' ? '已完成' : r.action_status ? '已采纳' : '待办已移除'} · ${r.suggestion}` : ''}
        </small>
      </div>)}
    </div>
    <small className="muted">从左到右依次为日期、进度、实际值、预计值。竖线标记预计进度。</small>
  </div>
}

export default function GoalReview({ goal, reload }) {
  const url = '/api/goals/' + goal.id
  const [data, setData] = useState(null)
  const [title, setTitle] = useState('')
  const [value, setValue] = useState(goal.current_value)
  const [deadline, setDeadline] = useState(goal.deadline || '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [feedback, setFeedback] = useState('')
  const [checked, setChecked] = useState([])
  const [generating, setGenerating] = useState(false)

  async function refresh(ai = false, operation = null) {
    setBusy(true)
    setGenerating(ai)
    setError('')
    setFeedback('')
    try {
      if (operation) {
        await operation()
        await reload()
      }
      const entries = ai ? (data?.evidence?.entries || []).filter(e => checked.includes(e.id))
        .map(({ id, version }) => ({ id, version })) : []
      const result = await api.post(url + '/review' + (ai ? '?ai=true' : ''), { entries })
      setData(result)
      setChecked(result.selected_ids || [])
      if (!ai || result.source === 'ai' || title === data?.suggestion) setTitle(result.suggestion)
      if (ai && result.source === 'local') setFeedback('模型未返回有效建议，已保留本地建议。')
      else if (operation && !result.decision) setFeedback('进度已更新。')
    } catch (e) {
      if (ai && (e.status === 409 || e.status === 404)) {
        setChecked([])
        setData(null)
        setTitle('')
      }
      setError(e.message)
    } finally {
      setGenerating(false)
      setBusy(false)
    }
  }
  useEffect(() => { refresh() }, [goal.id])
  const save = event => {
    event.preventDefault()
    refresh(false, () => api.put(url, {
      version: goal.version, deadline: deadline || null, ...(goal.tracking === 'numeric' && { current_value: Number(value) }),
    }))
  }
  const decide = decision => refresh(false, () => api.post(url + '/review/decision', {
    day: data.day, decision, source: data.source, title: title.trim(), task_id: data.goal.next_task_id,
  }))

  return <section className="panel-soft goal-review" aria-label={goal.title + '的进度复盘'}>
    {error && <div className="row" role="alert">{error}
      <button className="ghost" onClick={() => refresh()} disabled={busy}>重新加载</button>
    </div>}
    {feedback && <div role="status">{feedback}</div>}
    {!data && busy && <span>正在读取进度…</span>}
    {data && <div className="review-columns">
      <div className="form-stack">
        <div>
          <strong>实际 {Math.round(data.goal.progress * 1000) / 10}%</strong>
          {data.goal.expected != null && <span> · 预计 {data.goal.expected}% · {gapText(data.goal.gap)}</span>}
          <div className="muted">{goal.tracking === 'habit'
            ? '每周一重新计数。同一天完成多次计为一天，预计值按本周已过天数估算。'
            : '预计进度按创建日至截止日线性估算。当天快照可更新，过去的快照保持不变。'}</div>
          {data.stagnant && <span className="badge warn">连续 7 天进度未变化，建议缩小下一步</span>}
        </div>
        <ReviewEvidence data={data} />
        {goal.status === 'active' && <form className="row review-form" onSubmit={save}>
          {goal.tracking === 'numeric' && <label>当前累计值（{goal.unit || '单位'}）
            <input required type="number" min="0" max="1000000000000" step="any" value={value}
              onChange={e => setValue(e.target.value)} /></label>}
          <label>调整截止日<DateInput value={deadline} onChange={e => setDeadline(e.target.value)} /></label>
          <button className="ghost" disabled={busy}>更新进度</button>
        </form>}
        {data.decision === 'accepted'
          ? <div role="status">今日已采纳建议。 <Link to="/">查看今日待办 →</Link></div>
          : data.decision === 'ignored' ? <span>今日已忽略建议。</span>
          : data.goal.progress >= 1 ? <span>已达到目标进度。</span>
          : goal.status === 'active' && <div className="form-stack">
            <label>{data.source === 'ai' ? 'AI 建议' : '本地建议'} · 可编辑
              <input aria-label="复盘建议" maxLength={256} value={title} disabled={busy}
                onChange={e => setTitle(e.target.value)} /></label>
            <ReviewScope data={data} busy={busy} checked={checked} setChecked={setChecked} />
            {generating && <div role="status">正在生成建议并核对引用…</div>}
            <div className="row">
              <button disabled={busy || !title.trim()} onClick={() => decide('accepted')}>采纳并加入今日</button>
              <button className="ghost" disabled={busy} onClick={() => refresh(true)}>AI 调整建议</button>
              <button className="text-button" disabled={busy} onClick={() => decide('ignored')}>今天忽略</button>
            </div>
            <small className="muted">采纳后新增一条 15 分钟待办，不会自动更改目标进度。</small>
          </div>}
      </div>
      <History history={data.history} today={data.day} followUp={data.follow_up} />
    </div>}
  </section>
}
