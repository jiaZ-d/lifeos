import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { Stat } from './Stat.jsx'
import { Loading } from './Feedback.jsx'
import ActualTime from './ActualTime.jsx'

const status = { done: '按周完成', late: '跨周完成', unknown: '完成日未知', given_up: '已放弃', unfinished: '未完成' }

export default function WeekResults({ revision, onTimeChange }) {
  const [offset, setOffset] = useState(1)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let active = true
    setError('')
    api.get('/api/goals/weekly-results?weeks_ago=' + offset)
      .then(result => { if (active) setData(result) })
      .catch(e => { if (active) setError(e.message) })
    return () => { active = false }
  }, [offset, revision, retry])
  function change(value) {
    setData(null)
    setOffset(value)
  }
  return <section className="card week-results" aria-label="周计划回顾">
    <div className="section-heading">
      <h2>周计划回顾</h2>
      <div className="row">
        <button type="button" className="ghost" disabled={offset === 52} onClick={() => change(offset + 1)}>前一周</button>
        <button type="button" className="text-button" disabled={offset === 0} onClick={() => change(0)}>本周</button>
        <button type="button" className="ghost" disabled={offset === 0} onClick={() => change(offset - 1)}>后一周</button>
      </div>
    </div>
    {error ? <p role="alert">{error} <button className="text-button" onClick={() => setRetry(n => n + 1)}>重试</button></p>
      : !data ? <Loading label="正在读取周计划…" /> : <>
        <p className="muted">{data.start} 至 {data.end} · {offset === 0 && '本周进行中 · '}只统计从下周计划确认的待办，改期后仍归入原周。</p>
        {!data.total ? <p>这周没有可追踪的计划。<Link className="inline-link" to="/goals?week=next">安排下周 →</Link></p> : <>
          <div className="stat-grid">
            <Stat label="周末前完成" value={data.completed} total={data.total} unit="项" />
            <Stat label="日期有变" value={data.moved} unit="项" />
            <Stat label="可比用时" value={data.samples} unit="项" />
          </div>
          {data.samples ? <div className="panel-soft">
            <strong>每项平均相差多少分钟</strong>
            <div className="week-errors">
              {Object.entries({ base: '基础估时', suggested: '系统建议', confirmed: '确认计划' }).map(([key, name]) =>
                <div key={key}><span className="muted">{name}</span><strong>{data.mae[key]} 分钟</strong></div>)}
            </div>
            <small className="muted">三组都使用相同的 {data.samples} 项已完成且记录过用时的待办，取估时与实际用时之差的绝对值，再求平均。数值越小越准确。</small>
          </div> : <p className="muted">记录实际用时后，可比较基础估时、系统建议和最终确认的准确度。</p>}
          <details>
            <summary>查看 {data.total} 项安排与实际用时</summary>
            {data.items.map(item => <div key={item.id} className="week-result-row">
              <div className="section-heading"><strong>{item.title}</strong><span className="badge">{status[item.result]}</span></div>
              <small className="muted">原定 {item.original_date}{item.original_date !== item.date && ' → ' + item.date}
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
