import React from 'react'
import { Link } from 'react-router-dom'
import { gapText } from '../lib/format.js'
import { gapTrend, reviewDay, reviewHint } from '../lib/reviewGuide.js'
import { Segmented } from './Segmented.jsx'
import { ReviewScope } from './ReviewEvidence.jsx'
import './ReviewAction.css'

export function ReviewSummary({ data }) {
  const { goal, evidence } = data
  const minutes = evidence.recorded_minutes
  const actual = Math.round(goal.progress * 1000) / 10
  return <div className="review-summary">
    <div className="row">
      <strong>实际 {actual}%</strong>
      {goal.expected != null && <span className="muted">预计 {goal.expected}%</span>}
      <span className={goal.gap < 0 ? 'badge warn' : 'badge'}>{gapText(goal.gap)}</span>
    </div>
    <div className="progress" aria-hidden="true">
      <div style={{ width: actual + '%' }} />
      {goal.expected != null && <i style={{ left: goal.expected + '%' }} />}
    </div>
    <p>{reviewHint(data)}</p>
    <small className="muted">{gapTrend(evidence.facts, goal.gap)}近 7 天完成 {evidence.facts.completed} 项，
      {minutes == null ? '未记用时' : `记录投入 ${minutes} 分钟`}。</small>
  </div>
}

const stateLabel = {
  open: '待完成', done: '已完成', debt: '待处理', waiting: '等待中', given_up: '已放弃', deleted: '待办已删除',
}

export function Observation({ data }) {
  const items = data.monitoring
  if (!items?.length) return null
  return <div className="review-watch">
    <strong>接下来核对</strong>
    {items.map(item => <div key={item.day}>
      <div className="row">
        <span className={'badge' + (item.status === 'done' ? ' green' : '')}>{stateLabel[item.status]}</span>
        <small>{item.check_on} 对比进度</small>
      </div>
      <div>{item.title}</div>
      <small className="muted">{item.day.slice(5)} {item.source === 'existing' ? '沿用' : '采纳'}
        {item.status === 'open' && ` · ${reviewDay(item.day, 6)} 前完成（含当天）`}
      </small>{' '}
      {item.today_id && <Link className="inline-link" to={'/#today-action-' + item.today_id}>
        {item.day === data.day ? '查看今日待办 →' : '查看这条待办 →'}
      </Link>}
    </div>)}
    <small className="muted">采纳日算第 1 天。满 7 天后用当天快照比较，缺少快照会标明。</small>
  </div>
}

function ExistingStep({ choices, id, choose, busy, onLink }) {
  const { existing, eligible } = choices
  const item = existing.find(a => a.id === id) || existing[0]
  return <>
    <div className="review-candidates" role="radiogroup" aria-label="选择今日待办">
      {existing.map(a => <label key={a.id} className="review-candidate">
        <input type="radio" name="review-action" value={a.id} disabled={busy}
          checked={a.id === item.id} onChange={() => choose(a.id)} />
        <span>
          <strong>{a.title}</strong>
          <small className="muted">{a.minutes ? a.minutes + ' 分钟' : '未估时'}
            {a.postponed > 0 && ' · 已顺延 ' + a.postponed + ' 次'}</small>
        </span>
      </label>)}
    </div>
    <small className="muted">{eligible > existing.length && '优先列出顺延次数最多的 5 项。'}沿用会保留原安排，不重复添加。</small>
    <div className="row">
      <button type="button" disabled={busy} onClick={() => onLink(item.id)}>确认沿用</button>
      <Link to={'/#today-action-' + item.id} className="inline-link">查看待办 →</Link>
    </div>
  </>
}

export default function ReviewAction({ data, draft, edit, busy, generating, onDecide, onLink,
  onGenerate, checked, setChecked }) {
  const { choices } = data
  if (!choices) return null
  const { existing, budget } = choices
  const reuse = existing.length > 0 && draft.mode === 'existing'
  const minutes = Number(draft.minutes)
  const valid = Number.isInteger(minutes) && minutes > 0 && minutes <= 240
  const over = valid && budget.remaining != null && minutes > budget.remaining
  const duplicate = existing.some(a => a.title.trim().toLowerCase() === draft.title.trim().toLowerCase())
  return <div className="review-action form-stack">
    <div className="section-heading">
      <strong>今天做哪一步</strong>
      <small className="muted">{reviewDay(data.day, 7)} 回看</small>
    </div>
    {existing.length > 0 && <Segmented label="选择行动方式" disabled={busy} value={draft.mode}
      options={[['existing', '沿用待办'], ['new', '新增一步']]} onChange={mode => edit({ mode })} />}
    {reuse ? <ExistingStep choices={choices} id={draft.id} busy={busy} choose={id => edit({ id })} onLink={onLink} />
      : <>
        <div className="review-inputs">
          <label>{draft.source === 'ai' ? 'AI 建议' : '本地建议'} · 可编辑
            <textarea aria-label="复盘建议" maxLength={256} rows={2} value={draft.title} disabled={busy}
              onChange={e => edit({ title: e.target.value.replace(/[\r\n]+/g, ' '), edited: true })} /></label>
          <label>预计分钟
            <input type="number" aria-label="复盘待办分钟数" inputMode="numeric" min="1" max="240" step="1"
              value={draft.minutes} disabled={busy} aria-invalid={!valid || over}
              onChange={e => edit({ minutes: e.target.value })} /></label>
        </div>
        {draft.previous && <button type="button" className="text-button" disabled={busy}
          onClick={() => edit({ ...draft.previous, previous: null })}>恢复我的原稿</button>}
        <div className="review-budget" role="status">
          <span>今日已安排 {budget.used} 分钟{budget.limit != null && `，预算 ${budget.limit} 分钟`}。</span>
          {!valid ? <span className="over">请填写 1 至 240 的整数。</span>
            : over ? <span className="over">还剩 {budget.remaining} 分钟。请缩短时长或<Link className="inline-link" to="/">调整今日安排</Link>。</span>
            : <span>新增后共 {budget.used + minutes} 分钟{budget.remaining != null && `，还剩 ${budget.remaining - minutes} 分钟`}。</span>}
          {duplicate && <span className="over">已有同名待办，请切换到「沿用待办」或修改标题。</span>}
        </div>
        <ReviewScope data={data} busy={busy} checked={checked} setChecked={setChecked} />
        {generating && <div role="status">正在生成建议并核对引用…</div>}
        <div className="row">
          <button disabled={busy || !draft.title.trim() || !valid || over || duplicate}
            onClick={() => onDecide('accepted')}>采纳并加入今日</button>
          <button className="ghost" disabled={busy} onClick={onGenerate}>AI 调整建议</button>
        </div>
        <small className="muted">{data.goal.tracking === 'plan'
          ? '新增后会重新计算进度。七天后按新增后的计划比较。'
          : data.goal.tracking === 'habit' ? '按打卡天数计算，同一天只计一次。' : '完成后请手动更新累计值。'}</small>
      </>}
    <button className="text-button" disabled={busy} onClick={() => onDecide('ignored')}>今天忽略</button>
  </div>
}
