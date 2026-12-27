import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { Loading } from './Feedback.jsx'

const outcomes = { unset: '未设成果', pending: '未确认交付', delivered: '已确认交付' }

export default function FourWeeks({ revision }) {
  const [open, setOpen] = useState(false)
  const [retry, setRetry] = useState(0)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    const { signal } = controller
    setData(null)
    setError('')
    api.get('/api/goals/weekly-patterns', { signal })
      .then(result => { if (!signal.aborted) setData(result) })
      .catch(e => { if (!signal.aborted) setError(e.message) })
    return () => controller.abort()
  }, [open, revision, retry])

  return <section className="card four-weeks" aria-label="近四周对照">
    <div className="section-heading">
      <h2>近四周对照</h2>
      <button type="button" className="ghost" aria-expanded={open} onClick={() => setOpen(value => !value)}>
        {open ? '收起对照' : '查看近四周'}
      </button>
    </div>
    {open && (error ? <p role="alert">{error} <button className="text-button" onClick={() => setRetry(n => n + 1)}>重试</button></p>
      : !data ? <Loading label="正在读取四周记录…" /> : <>
        <p className="muted">最近四个已结束的自然周。交付由你确认，投入按实际记录日计算。</p>
        <div className="four-week-list">
        {data.weeks.map(w => <div className="week-result-row" key={w.start}>
          <div className="section-heading">
            <Link className="inline-link" to={'/stats?view=week&week=' + w.start}>{w.start} 当周 →</Link>
            <strong>{outcomes[w.outcome]}</strong>
          </div>
          <span>{w.minutes == null ? '用时未记' : '投入 ' + w.minutes + ' 分钟'}
            {w.steps > 0 && ` · 成果步骤完成 ${w.completed_steps} / ${w.steps} 项`}</span>
          {w.planned > 0 && <span>周末前完成 {w.on_time} / {w.planned} 项 · 确认后日期有变 {w.moved} 项
            {w.choices ? ` · 确认时改期 ${w.changed} / ${w.choices} 项` : ' · 建议日期未记'}</span>}
        </div>)}
        </div>
        {data.repeated.map(item => <p key={item.weekday}>有 {item.weeks} 周，你在确认时改了周{'一二三四五六日'[item.weekday]}的建议日期。
          下次排计划时，可以先核对当天的空闲时间。</p>)}
        <Link className="inline-link" to="/goals?week=next">核对下周安排 →</Link>
      </>)}
  </section>
}
