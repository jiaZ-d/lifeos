import React, { useEffect, useState } from 'react'
import { ReviewEvidence } from './ReviewEvidence.jsx'
import DateInput from './DateInput.jsx'
import ReviewAction, { Observation, ReviewSummary } from './ReviewAction.jsx'
import { api } from '../api.js'

function FollowUp({ report }) {
  if (!report || (!report.items.length && !report.pending)) return null
  const results = { done: '7 天内完成', late: '逾期完成', unfinished: '未完成', deleted: '待办已删除', unknown: '完成日期未知' }
  const signed = n => (n > 0 ? '+' : '') + n
  return <details className="review-outcomes">
    <summary>采纳后 7 天 · {report.rate == null ? '等待观察' : `按期完成 ${report.completed}/${report.items.length}（${report.rate}%）`}</summary>
    <small className="muted">统计近 30 天采纳且已满 7 天的建议，按当前待办状态和完成日期核算。采纳日算第 1 天，另有 {report.pending} 项观察中。</small>
    {report.items.map(item => <div key={item.day}>
      <div className="row"><time dateTime={item.day}>{item.day.slice(5)}</time>
        {item.source !== 'unknown' && <small>{item.source === 'ai' ? 'AI 建议' : item.source === 'existing' ? '沿用待办' : '本地建议'}</small>}
        <span className="badge">{results[item.result]}</span>
      </div>
      <div>{item.title}</div>
      <small className="muted">{item.reason === 'missing' ? '缺少 7 天后的快照'
        : item.reason === 'changed' ? '期限或目标口径已调整，暂不比较'
        : <>{item.end.slice(5)} 较{item.baseline === 'after_add' ? '新增待办后' : item.baseline === 'decision' ? '采纳时' : '当日快照'}进度 {signed(item.change)} 个百分点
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
  const [draft, setDraft] = useState(null)
  const [value, setValue] = useState(goal.current_value)
  const [deadline, setDeadline] = useState(goal.deadline || '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [feedback, setFeedback] = useState('')
  const [checked, setChecked] = useState([])
  const [generating, setGenerating] = useState(false)
  const edit = patch => setDraft(d => ({ ...d, ...patch }))

  async function refresh({ ai = false, operation, retry = false } = {}) {
    setBusy(true)
    setGenerating(ai)
    setError('')
    setFeedback('')
    let written = false
    try {
      if (operation) {
        await operation()
        written = true
      }
      if (operation || retry) await reload()
      const entries = ai ? data.evidence.entries.filter(e => checked.includes(e.id))
        .map(({ id, version }) => ({ id, version })) : []
      const result = await api.post(url + '/review' + (ai ? '?ai=true' : ''), {
        entries, revision: ai ? data.choices.revision : undefined,
      })
      setData(result)
      setChecked(result.selected_ids || [])
      if (!ai) {
        setValue(result.goal.current_value)
        setDeadline(result.goal.deadline || '')
      }
      const choices = result.choices
      if (choices) {
        const keep = draft?.edited && (!ai || result.source !== 'ai')
        const remaining = choices.budget.remaining
        setDraft({
          title: keep ? draft.title : result.suggestion, edited: Boolean(keep),
          source: keep ? draft.source : result.source,
          previous: ai && !keep && draft?.edited
            ? { title: draft.title, source: draft.source, edited: true } : draft?.previous,
          minutes: draft?.minutes ?? Math.min(15, remaining || 15),
          mode: !ai && !keep && choices.existing.length && draft?.mode !== 'new' ? 'existing' : 'new',
          id: choices.existing[0]?.id,
        })
        if (retry && keep) setFeedback('已保留你编辑的标题，请核对最新安排后再确认。')
      } else {
        setDraft(null)
      }
      if (ai && result.source === 'local' && !result.decision) setFeedback('模型未返回有效建议，已保留本地建议或编辑内容。')
      else if (written && !result.decision) setFeedback('进度已更新。')
    } catch (e) {
      // A failed acknowledgement may hide a successful write. Read the
      // decision before offering another submission. Keep user edits in memory.
      if (operation || ai || retry) {
        setChecked([])
        setData(null)
      }
      setError(written ? '已保存，但刷新失败。请重新加载核对结果。'
        : operation && !e.status ? '暂时无法确认保存结果，请重新加载核对。' : e.message)
    } finally {
      setGenerating(false)
      setBusy(false)
    }
  }
  useEffect(() => { refresh() }, [goal.id])
  const progressEdited = data && (deadline !== (data.goal.deadline || '') ||
    (data.goal.tracking === 'numeric' && (value === '' || Number(value) !== data.goal.current_value)))
  const save = event => {
    event.preventDefault()
    refresh({ operation: () => api.put(url, {
      version: data.goal.version, deadline: deadline || null,
      ...(data.goal.tracking === 'numeric' && { current_value: Number(value) }),
    }) })
  }
  const decide = decision => refresh({ operation: () => api.post(url + '/review/decision', {
    day: data.day, decision, source: draft.source, title: draft.title.trim(), task_id: data.goal.next_task_id,
    revision: data.choices.revision, minutes: decision === 'accepted' ? Number(draft.minutes) : undefined,
  }) })
  const link = id => refresh({ operation: () => api.post(url + '/review/link', {
    day: data.day, action_id: id, revision: data.choices.revision,
  }) })

  return <section className="panel-soft goal-review" id={'goal-review-' + goal.id} tabIndex={-1} aria-label={goal.title + '的进度复盘'}>
    {error && <div className="row" role="alert">{error}
      <button className="ghost" onClick={() => refresh({ retry: true })} disabled={busy}>重新加载</button>
    </div>}
    {feedback && <div role="status">{feedback}</div>}
    {!data && busy && <span>正在读取进度…</span>}
    {data && <div className="review-columns">
      <div className="form-stack">
        <ReviewSummary data={data} />
        <ReviewEvidence data={data} />
        {data.goal.status === 'active' && <form className="row review-form" onSubmit={save}>
          {data.goal.tracking === 'numeric' && <label>当前累计值（{data.goal.unit || '单位'}）
            <input required type="number" min="0" max="1000000000000" step="any" value={value} disabled={busy}
              onChange={e => setValue(e.target.value)} /></label>}
          <label>调整截止日<DateInput disabled={busy} value={deadline} onChange={e => setDeadline(e.target.value)} /></label>
          <button className="ghost" disabled={busy}>更新进度</button>
          {progressEdited && <button type="button" className="text-button" disabled={busy} onClick={() => {
            setValue(data.goal.current_value)
            setDeadline(data.goal.deadline || '')
          }}>撤销修改</button>}
        </form>}
        {data.decision === 'accepted'
          ? <div role="status">{data.monitoring[0]?.source === 'existing'
            ? '已沿用今日待办，没有新增安排。' : '今日已采纳建议。'}</div>
          : data.decision === 'ignored' ? <span>今日已忽略建议。</span>
          : progressEdited ? <small role="status">请先更新进度或撤销修改，再选择今天的行动。</small>
          : data.choices && draft && <ReviewAction data={data} draft={draft} edit={edit} busy={busy}
            generating={generating} onDecide={decide} onLink={link} onGenerate={() => refresh({ ai: true })}
            checked={checked} setChecked={setChecked} />}
      </div>
      <div className="form-stack">
        <Observation data={data} />
        <History history={data.history} today={data.day} followUp={data.follow_up} />
      </div>
    </div>}
  </section>
}
