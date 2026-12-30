import React from 'react'
import { Link } from 'react-router-dom'
import { gapText } from '../lib/format.js'

function signals(g) {
  const list = []
  if (g.left != null && g.left <= 7) list.push(g.left < 0 ? '逾期 ' + -g.left + ' 天' : g.left ? g.left + ' 天后截止' : '今天截止')
  if (g.gap < 0) list.push(gapText(g.gap))
  if (g.stalled) list.push('连续 7 天未推进')
  if (g.delayed) list.push('有多次顺延的待办')
  return list.join(' · ')
}

export default function TodayFocus({ data, retry }) {
  return <section className="card today-focus" aria-label="目标提醒">
    <div className="section-heading">
      <h2>目标提醒</h2>
      <Link className="inline-link" to="/goals?priority=week">月周优先建议 →</Link>
    </div>
    {data === null ? <p role="alert">暂时无法读取目标。<button className="text-button" onClick={retry}>重试</button></p>
      : !data ? <p className="muted">正在核对进度…</p>
      : !data.active.length ? <p className="muted">创建目标后，这里会提醒你注意截止日期、延期和进度变化。</p>
      : !data.focus.length ? <p className="muted">有 {data.active.length} 个目标在推进，暂时没有需要优先处理的提醒。</p>
      : <>
        {data.focus.map(g => <div className="focus-goal" key={g.id}>
          <div className="section-heading">
            <strong>{g.title}</strong>
            <span>{g.progress}%</span>
          </div>
          <progress value={g.progress} max="100" aria-label={g.title + '的进度'} />
          <p>{signals(g)}</p>
          <div className="section-heading">
            <small className="muted">{g.scheduled ? '今天已有待办' : g.delayed ? '先看看顺延原因' : '可在复盘中调整'}</small>
            <Link className="inline-link" to={'/goals?review=' + g.id}>复盘与安排 →</Link>
          </div>
        </div>)}
        {data.risk_count > data.focus.length && <small>还有 {data.risk_count - data.focus.length} 个目标需要关注。</small>}
      </>}
    <div className="focus-footer row">
      <Link to="/stats?view=week" className="inline-link">回顾上周 →</Link>
      <Link to="/stats?view=long" className="inline-link">月季回顾 →</Link>
    </div>
  </section>
}
