import React, { useId, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { useViewChoice } from '../lib/usePagePosition.js'
import { Disclosure } from './Disclosure.jsx'
import { PromptModal } from './Modal.jsx'
import { Segmented } from './Segmented.jsx'
import { EditFocus } from './WeekFocus.jsx'

function Evidence({ evidence: e, week }) {
  const unit = week ? '周' : '月'
  const facts = []
  if (e.previous_done || e.previous_unfinished) facts.push('上' + unit + '完成 ' + e.previous_done + ' 项')
  if (e.previous_unfinished) facts.push('上期仍未完成 ' + e.previous_unfinished + ' 项')
  if (e.current_done || e.previous_done || e.minutes != null) facts.push('本' + unit + '完成 ' + e.current_done + ' 项')
  if (e.minutes != null) facts.push('投入 ' + e.minutes + ' 分钟')
  return facts.length ? <small className="priority-facts">{facts.join(' · ')}</small> : null
}

export default function GoalPriorities({ data, goals, day, compact, initialPeriod, onReview, onPlan, onSaved }) {
  const id = useId()
  const [period, setPeriod] = useViewChoice('priorityPeriod', initialPeriod === 'month' ? 'month' : 'week')
  const [expanded, setExpanded] = useViewChoice('prioritiesOpen', null)
  const [chosen, setChosen] = useState(null)
  const [editingMonth, setEditingMonth] = useState(false)
  const report = data?.[period]
  if (!report) return null
  const week = period === 'week'
  const focus = data.week.focus
  const monthly = goals.find(g => g.priority_month === data.month.start && g.status === 'active')
  if (!report.items.length && !monthly && !focus) return null
  const active = goals.filter(g => g.status === 'active' && g.progress < 1)
  const open = expanded ?? (!compact || Boolean(initialPeriod))
  const range = report.start.slice(5) + ' 至 ' + report.end.slice(5)
  const byId = new Map(goals.map(g => [g.id, g]))
  const saveMonth = async value => {
    const goalId = Number(value) || null
    if (goalId !== (monthly?.id ?? null)) {
      await api.put('/api/goals/priorities/month', {
        month: data.month.start, goal_id: goalId, previous_goal_id: monthly?.id ?? null,
        version: (byId.get(goalId) || monthly).version,
      })
      await onSaved()
    }
    setEditingMonth(false)
  }
  return <section className="priorities" aria-label="目标优先建议">
    <div className="priority-head">
      <Disclosure open={open} aria-controls={id} aria-label={open ? '收起优先建议' : '展开优先建议'}
        onToggle={() => setExpanded(!open)}>
        <strong>优先建议</strong>
        {!compact && <span className="muted">{range}</span>}
      </Disclosure>
      <Segmented label="建议周期" value={period} options={[['week', '本周'], ['month', '本月']]}
        onChange={value => { setPeriod(value); setExpanded(true) }} />
    </div>
    <div id={id} hidden={!open}>
      <div className="priority-note section-heading">
        <span className="muted">{compact && range + ' · '}
          {report.items.length ? <>
            {week ? '结合本周成果、待办和顺延记录' : '结合截止日期、进度差距和上月完成情况'}
            {report.eligible_count > report.items.length ? '，从 ' + report.eligible_count + ' 个目标中选出 ' + report.items.length + ' 个。' : '排序。'}
            建议不会新增待办。
          </> : '当前没有需要优先推进的目标。'}
        </span>
        {!week && (monthly || active.length > 0) && <button type="button" className="ghost" onClick={() => setEditingMonth(true)}>
          {monthly ? '调整本月重点' : '选择本月重点'}
        </button>}
      </div>
      {!week && monthly?.progress >= 1 && <p className="muted">本月重点「{monthly.title}」已达标，可以回顾已完成的成果。</p>}
      {week && focus && <div className="priority-focus">
        <span className="badge primary">{focus.finished ? '本周已交付' : '本周成果'}</span>
        <strong>{focus.outcome}</strong>
        <Link className="inline-link" to={focus.finished ? '/stats?view=week&current=1' : '/#week-focus'}>
          {focus.finished ? '查看本周回顾' : '去今日查看'} →
        </Link>
      </div>}
      <ol className="priority-list">
        {report.items.map(item => {
          const goal = byId.get(item.goal_id)
          return <li className="priority-item" key={item.goal_id}>
            <span className="priority-rank" aria-hidden="true">{item.rank}</span>
            <div className="priority-main">
              <div className="priority-title"><strong>{item.title}</strong><span>{item.reason}</span></div>
              {item.adjustment && <p>{item.adjustment}</p>}
              <Evidence evidence={item.evidence} week={week} />
              {item.pending_title && <small className="priority-pending" title={item.pending_title}>
                已有待办{item.evidence.pending > 1 && ' ' + item.evidence.pending + ' 项'} · {item.pending_title}
              </small>}
            </div>
            <div className="priority-actions">
              {week && !focus && <button className="ghost" type="button" onClick={() => setChosen(goal)}>设为本周成果</button>}
              {item.debt_action_id && <Link className="inline-link" to={'/agenda?action=' + item.debt_action_id}>处理待决定</Link>}
              {item.pending_action_id && <Link className="inline-link" to={'/agenda?action=' + item.pending_action_id}>查看待办</Link>}
              {!item.debt_action_id && !item.pending_action_id && (item.waiting_action_id
                ? <Link className="inline-link" to={'/agenda?action=' + item.waiting_action_id}>查看等待事项</Link>
                : !(week && focus?.finished && focus.goal_id === goal.id) && <button className="text-button" type="button" onClick={() => onPlan(goal)}>
                  {goal.task_count ? '查看计划' : '按需拆解'}
                </button>)}
              <button className="text-button" type="button" onClick={() => onReview(item.goal_id)}>查看复盘</button>
            </div>
          </li>
        })}
      </ol>
    </div>
    {editingMonth && <PromptModal open title="本月重点" selectLabel="优先推进的目标" confirm="保存本月重点"
      description="本月优先显示这个目标，也会影响每周建议。到下月自动恢复推荐，不会拆解任务或安排待办。"
      initial={String(monthly?.id || '')} onClose={() => setEditingMonth(false)} onSubmit={saveMonth}
      options={[
        ...(monthly ? [{ id: '0', label: '取消重点，按实际进展推荐' }] : []),
        ...(monthly?.progress >= 1 ? [{ id: monthly.id, label: monthly.title + '（已达标）' }] : []),
        ...active.map(g => ({ id: g.id, label: g.title })),
      ]} />}
    {chosen && <EditFocus mode="step" day={day} suggestedGoal={chosen} active={active}
      onClose={() => setChosen(null)} onSaved={async () => { setChosen(null); await onSaved() }} />}
  </section>
}
