import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { gapText } from '../lib/format.js'
import EstimateErrors from './EstimateErrors.jsx'
import { api } from '../api.js'
import { Segmented } from './Segmented.jsx'
import { Stat } from './Stat.jsx'
import { Loading } from './Feedback.jsx'

const reasons = { missing: '缺少期初或期末快照', habit: '习惯按周统计', changed: '目标口径已变' }
const sources = { weekday: '近 8 周同一星期几的实际用时', actual: '近 14 天实际用时', estimate: '近 14 天预计用时' }
const label = (period, unit) => unit === 'month' ? period.start.slice(0, 7)
  : period.start.slice(0, 4) + ' Q' + Math.ceil(Number(period.start.slice(5, 7)) / 3)

function Advice({ today }) {
  const b = today.budget
  return <section className="card decision-card" aria-label="今日时间建议">
    <div className="section-heading">
      <h2>今日时间建议</h2>
      <Link className="inline-link" to="/">查看今日待办 →</Link>
    </div>
    <p>{today.date} · 已安排 {b.used} 分钟{b.untimed > 0 && '，另有 ' + b.untimed + ' 项未计时'}。
      {b.remaining != null && '建议最多再安排 ' + b.remaining + ' 分钟。'}
    </p>
    <small className="muted">{today.basis
      ? sources[today.basis] + '中位数为 ' + today.typical + ' 分钟，参考 ' + today.days + ' 天。'
      : '近期样本不足，暂不推算每天可用的时间。'}
      {today.limit != null && '手动预算 ' + today.limit + ' 分钟。'}
      {today.limit != null && today.basis && '按两者较小值计算。'}</small>
    {b.untimed > 0 ? <p>先为已有待办补上估时，再分配余量。</p>
      : today.suggestions.length > 0 && <div className="panel-soft">
        <strong>可优先留给这些目标</strong>
        {today.suggestions.map(g => <div key={g.id} className="advice-row">
          <Link className="inline-link" to={'/goals?review=' + g.id}>{g.title}</Link>
          <b>{g.minutes} 分钟</b>
          <small className="muted">{g.gap < 0 && gapText(g.gap) + ' · '}
            {g.days ? '参考 ' + g.days + ' 天相近待办' : '按 15 分钟起步'}，受剩余时间限制</small>
        </div>)}
        <small>建议仅供参考，点击目标可复盘并手动安排。</small>
      </div>}
    {today.delayed.length > 0 && <>
      <h3>反复顺延的待办</h3>
      {today.delayed.map(a => <div key={a.id} className="advice-row">
        <strong>{a.title}</strong><span className="badge warn">顺延 {a.postpone_count} 次</span>
        <small>{a.minutes > 0 ? '预计 ' + a.minutes + ' 分钟。' : '尚未估时。'}
          {a.minutes > b.limit && b.limit != null ? '单项已超过今日建议总量，考虑拆成更短的步骤。'
            : '检查是否缺少前置条件，或先确定一个能单独完成的步骤。'}</small>
      </div>)}
    </>}
  </section>
}

function Detail({ period }) {
  const [expanded, setExpanded] = useState(false)
  return <section className="card decision-card period-detail" aria-label="本期投入与进展">
    <div className="section-heading">
      <h2>{period.start} 至 {period.end}</h2>
      <Link className="inline-link" to="/goals?priority=month">本月优先建议 →</Link>
    </div>
    <div className="stat-grid">
      <Stat label="期末达标目标" value={period.observed ? period.achieved : '—'} total={period.observed || null} />
      <Stat label="完成待办" value={period.done} unit="项" />
      <Stat label="已记录用时" value={period.logged ? period.minutes : '—'} unit="分钟" />
    </div>
    {period.done > 0 && <p className="muted">按实际完成日期统计。{period.logged} 项记录了用时，{period.delayed} 项完成前顺延至少两次。</p>}
    {period.accuracy.samples > 0 && <div className="panel-soft">
      <strong>周计划每项平均估时误差</strong>
      <EstimateErrors mae={period.accuracy.mae} />
      <small className="muted">只比较本期完成且用时齐全的 {period.accuracy.samples} 项周计划待办，取绝对误差的平均值。
        {period.accuracy.samples < 3 && '样本较少，暂不判断哪种估时更准。'}</small>
    </div>}
    {!period.goals.length && <p>本期没有目标快照或已完成的待办。</p>}
    {(expanded ? period.goals : period.goals.slice(0, 8)).map(g => <div className="period-goal" key={g.id || 'other'}>
      <div className="section-heading">
        {g.id ? <Link className="inline-link" to={'/goals?review=' + g.id}>{g.title}</Link> : <strong>{g.title}</strong>}
        {g.end_progress != null && <strong>达成 {g.end_progress}%</strong>}
      </div>
      <div className="muted">完成 {g.done} 项 · {g.logged ? g.minutes + ' 分钟（' + g.logged + ' 项）' : '无用时记录'}
        {g.id && ' · ' + (g.change == null ? reasons[g.reason] : '进度 ' + (g.change > 0 ? '+' : '') + g.change + ' 个百分点')}</div>
      {g.signals.includes('flat') && <p>已投入至少两小时，进度提升不足 1 个百分点。请核对进度是否已更新，再检查下一步能否直接推动目标。</p>}
      {g.signals.includes('underestimated') && <p>{g.paired} 项原估 {g.estimated} 分钟，实际 {g.measured} 分钟。下次排程可多留时间。</p>}
      {g.signals.includes('delayed') && <p>{g.delayed} 项完成前多次顺延，建议回顾这些任务的前置条件。</p>}
    </div>)}
    {period.goals.length > 8 && <button type="button" className="ghost" onClick={() => setExpanded(!expanded)}>
      {expanded ? '收起明细' : '查看全部 ' + period.goals.length + ' 组'}</button>}
  </section>
}

export default function LongTermReview() {
  const [unit, setUnit] = useState('month')
  const [index, setIndex] = useState(0)
  const [data, setData] = useState(null)
  const [retry, setRetry] = useState(0)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    setError('')
    api.get('/api/stats/long-term?unit=' + unit)
      .then(result => { if (active) setData(result) })
      .catch(e => { if (active) setError(e.message) })
    return () => { active = false }
  }, [unit, retry])
  const switchUnit = value => {
    if (unit === value) return
    setIndex(0)
    setData(null)
    setUnit(value)
  }
  return <>
    <section className="card decision-card" aria-label="目标达标趋势">
      <div className="section-heading">
        <h2>目标达标趋势</h2>
        <Segmented label="统计周期" options={[['month', '月度'], ['quarter', '季度']]} value={unit} onChange={switchUnit} />
      </div>
      {error ? <p role="alert">{error}<button type="button" className="text-button" onClick={() => setRetry(n => n + 1)}>重试</button></p>
        : !data ? <Loading label="正在读取目标快照…" /> : <>
          <div className="period-axis"><span>选择周期</span><span>期末达标占比</span><span>达标 / 总数</span><span>完成待办</span></div>
          {data.periods.map((item, i) => <button type="button" className="period-select" key={item.start}
            aria-pressed={index === i} onClick={() => setIndex(i)}>
            <span>{label(item, unit)}{!i && ' · 至今'}</span>
            <span className="period-track">{item.observed > 0 && <span style={{ width: (100 * item.achieved / item.observed) + '%' }} />}</span>
            <span>{item.observed ? item.achieved + ' / ' + item.observed : '—'}</span>
            <span>{item.done} 项</span>
          </button>)}
          <small className="muted">选择周期查看明细。达标占比只统计期末有快照的非习惯目标，含此前已达标的目标。本期取当前进度，虚线表示缺少数据。</small>
        </>}
    </section>
    {data && <>
      <Detail key={data.periods[index].start} period={data.periods[index]} />
      <Advice today={data.today} />
    </>}
  </>
}
