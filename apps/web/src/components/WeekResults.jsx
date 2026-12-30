import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import EstimateErrors from './EstimateErrors.jsx'
import { useViewChoice } from '../lib/usePagePosition.js'
import { api } from '../api.js'
import { Stat } from './Stat.jsx'
import { Loading } from './Feedback.jsx'
import ActionEditor from './ActionEditor.jsx'
import ActualTime from './ActualTime.jsx'

const status = { waiting: '等待中', done: '按周完成', late: '跨周完成', unknown: '完成日未知', given_up: '已放弃', unfinished: '未完成' }

function Delivery({ intention, nextWeek, schedule }) {
  const { goal_id: goal, outcome, result, work } = intention
  const comparison = work?.progress
  const signed = value => (value > 0 ? '+' : '') + value
  return <div className="panel-soft week-delivery">
    <div className="row"><span className="badge">{result ? '已确认交付' : '尚未确认交付'}</span>
      <strong>{outcome}</strong></div>
    {result && <p>{result}</p>}
    {work && <>
      <div className="outcome-effort">
        <strong>已完成 {work.selected.completed} / {work.selected.total} 步 · {work.effort_minutes
          ? '已记 ' + work.effort_minutes + ' 分钟' : '用时未记'}</strong>
        <small className="muted">按本周投入日期累计，包含尚未完成的步骤。历史数据只列出能确认的关联。</small>
        {intention.steps.map(step => <div className="row" key={step.id}>
          <Link className="grow inline-link" to={'/agenda?action=' + step.id}>{step.title}</Link>
          <small>{step.completed ? '已完成' : step.status === 'waiting' ? '等待中' : '本周未完成'}
            {' · '}{step.effort_minutes ? step.effort_minutes + ' 分钟' : '用时未记'}</small>
          {nextWeek && step.status === 'open' && (step.reserve_date || step.date >= nextWeek.start
            ? <small className="muted">已安排至 {step.reserve_date || step.date}</small>
            : <button className="text-button" type="button" aria-label={'继续到下周 · ' + step.title}
              onClick={() => schedule(step)}>继续到下周</button>)}
        </div>)}
      </div>
      <div className="delivery-facts">
        <div>
          {(goal || work.effort_minutes !== work.actual_minutes) && <>
            <small>{goal ? '整个关联目标本周完成的待办' : '本周完成的关联步骤'} · 含跨周投入</small>
            <strong>{work.completed} 项 · {work.timed ? '已记 ' + work.actual_minutes + ' 分钟' : '用时未记'}</strong>
          </>}
          <small>已记用时 {work.timed} / {work.completed} 项，曾顺延 {work.postponed} 项</small>
          {work.paired > 0 && <small>可比的 {work.paired} 项原估 {work.planned} 分钟，实际 {work.measured} 分钟</small>}
        </div>
        {comparison && <div>
          <small>截至 {work.through} · 与上周同日比</small>
          {comparison.comparison_gap
            ? <><strong>暂不比较</strong><small>{comparison.comparison_gap}</small></>
            : <><strong>进度 {signed(comparison.progress_change)} 个百分点</strong>
              <small>{comparison.gap_change == null ? '缺少可比的预计进度'
                : '实际与预计的差值变化 ' + signed(comparison.gap_change) + ' 个百分点'}</small></>}
        </div>}
      </div>
    </>}
    {nextWeek && (!goal || intention.goal_status === 'active') &&
      <button type="button" className="ghost" onClick={() => schedule({
        title: ('跟进' + outcome).slice(0, 256), minutes: 15, goal_id: goal, goal_title: intention.goal_title,
      })}>新增下周一步</button>}
    {goal && <Link className="inline-link" to={'/goals?review=' + goal}>查看目标进度 →</Link>}
  </div>
}

export default function WeekResults({ revision, onTimeChange, current, week }) {
  const [query, setQuery] = useViewChoice('week', week ? 'week_start=' + encodeURIComponent(week) : 'weeks_ago=' + (current ? 0 : 1))
  const [pending, setPending] = useState(null)
  const [saved, setSaved] = useState(null)
  const [data, setData] = useState(null)
  const offset = data?.weeks_ago
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let active = true
    setError('')
    api.get('/api/goals/weekly-results?' + query)
      .then(result => { if (active) setData(result) })
      .catch(e => { if (active) setError(e.message) })
    return () => { active = false }
  }, [query, revision, retry])
  function change(value) {
    if (offset === value) return
    setData(null)
    setSaved(null)
    setQuery('weeks_ago=' + value)
  }
  return <section className="card week-results" aria-label="周计划回顾">
    <div className="section-heading">
      <h2>周计划回顾</h2>
      <div className="row">
        <button type="button" className="ghost" disabled={!data || offset === 52} onClick={() => change(offset + 1)}>前一周</button>
        <button type="button" className="text-button" disabled={!data || offset === 0} onClick={() => change(0)}>本周</button>
        <button type="button" className="ghost" disabled={!data || offset === 0} onClick={() => change(offset - 1)}>后一周</button>
      </div>
    </div>
    {error ? <p role="alert">{error} <button className="text-button" onClick={() => setRetry(n => n + 1)}>重试</button></p>
      : !data ? <Loading label="正在读取周计划…" /> : <>
        <div className="week-context">
          <span>{offset === 0 ? '本周 · ' : offset === 1 ? '上周 · ' : ''}{data.start} 至 {data.end}{offset === 0 && ' · 进行中'}</span>
          <strong>全周投入 · {data.effort_minutes != null ? '已记 ' + data.effort_minutes + ' 分钟' : '用时未记'}</strong>
          <Link id="week-timeline" className="inline-link" to={'/timeline?week=' + data.start}>查看这周记录与周报 →</Link>
          <Link className="inline-link" to="/goals?priority=week">本周优先建议 →</Link>
        </div>
        {data.intention && <Delivery intention={data.intention} nextWeek={data.next_week} schedule={setPending} />}
        {saved && <p role="status">已安排到 {saved.date}。 <Link className="inline-link" to={'/agenda?action=' + saved.id}>查看下周待办 →</Link></p>}
        {pending && data.next_week && <ActionEditor item={pending} nextWeek={data.next_week}
          onClose={() => setPending(null)} onSaved={item => {
            setSaved(item)
            setPending(null)
            setRetry(n => n + 1)
          }} />}
        <p className="muted">全周投入包含普通待办。下面只统计从「下周计划」确认的待办，改期后仍归入原周。</p>
        {!data.total ? <p>{data.intention ? '本周没有从下周草案确认的待办。' : '这周没有可追踪的计划。'}<Link className="inline-link" to="/goals?week=next">安排下周 →</Link></p> : <>
          <div className="stat-grid">
            <Stat label="周末前完成" value={data.completed} total={data.total} unit="项" />
            <Stat label="日期有变" value={data.moved} unit="项" />
            <Stat label="可比用时" value={data.samples} unit="项" />
          </div>
          <p className="muted">{data.choices
            ? `确认时另选日期 ${data.changed} / ${data.choices} 项。`
            : '没有记录原建议日期。'}
            {data.choices > 0 && data.choices < data.total && `另有 ${data.total - data.choices} 项缺少日期，未参与比较。`}
            “日期有变”比较确认日与当前安排日。</p>
          {data.samples ? <div className="panel-soft">
            <strong>每项平均相差多少分钟</strong>
            <EstimateErrors mae={data.mae} />
            <small className="muted">三组都使用相同的 {data.samples} 项已完成且记录过用时的待办，取估时与实际用时之差的绝对值，再求平均。数值越小越准确。</small>
          </div> : <p className="muted">记录实际用时后，可比较基础估时、系统建议和最终确认的准确度。</p>}
          <details>
            <summary>查看 {data.total} 项安排与实际用时</summary>
            {data.items.map(item => <div key={item.id} className="week-result-row">
              <div className="section-heading"><strong>{item.title}</strong><span className="badge">{status[item.result]}</span></div>
              <small className="muted">建议 {item.suggested_date || '未记录'} · 确认 {item.original_date || '未记录'}
                {item.original_date !== item.date && ' · 现排 ' + item.date}
                {item.rollovers > 0 && ` · 连续自动顺延 ${item.rollovers} 次`}
                {item.finished && ' · 完成于 ' + item.finished}</small>
              <div className="section-heading">
                <span>基础 {item.base} · 建议 {item.suggested} · 确认 {item.confirmed} 分钟</span>
                {item.finished && <ActualTime action={item} onSaved={onTimeChange} />}
              </div>
            </div>)}
          </details>
        </>}
      </>}
  </section>
}
