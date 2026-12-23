import React, { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api.js'
import WeeklyPlan from '../components/WeeklyPlan.jsx'
import { GoalMaterials } from '../components/GoalLinks.jsx'
import GoalReview, { gapText } from '../components/GoalReview.jsx'
import { Page } from '../components/Page.jsx'
import { ConfirmModal, MenuItem, MoreMenu } from '../components/Modal.jsx'
import { Icon } from '../components/Icon.jsx'
import DateInput from '../components/DateInput.jsx'
import { Disclosure } from '../components/Disclosure.jsx'
import { EmptyState, Loading, Notice } from '../components/Feedback.jsx'
import { DIMENSION_CN, MINUTES_OPTIONS, deadlineHint, formatDate } from '../lib/format.js'

const EMPTY_GOAL = { title: '', dimension: 'growth', deadline: '', tracking: 'plan', target: '', unit: '' }
const STATUS_BADGE = (status) => status === 'done' ? 'green' : status === 'doing' ? 'warn' : ''
const STATUS_LABEL = { backlog: '待办', doing: '进行中', done: '完成' }

export default function Goals() {
  const [goals, setGoals] = useState([])
  const [tasks, setTasks] = useState([])
  const [loading, setLoading] = useState(true)
  const [goalForm, setGoalForm] = useState(EMPTY_GOAL)
  const [notice, setNotice] = useState(null) // { text, error? }
  const [genMsg, setGenMsg] = useState({})
  const [generating, setGenerating] = useState(null) // goal whose plan is being generated
  const [nextAction, setNextAction] = useState(null)
  const [addingAction, setAddingAction] = useState(false)
  const [addedGoal, setAddedGoal] = useState(null)
  const [busy, setBusy] = useState(null)
  const [params] = useSearchParams()
  const [materialsId, setMaterialsId] = useState(() => Number(params.get('materials')) || null)
  const [reviewId, setReviewId] = useState(() => Number(params.get('review')) || null)
  const [week, setWeek] = useState(null)
  useEffect(() => {
    if (!loading && materialsId) scrollToGoal(materialsId)
  }, [loading, materialsId])
  const scrollToGoal = id => document.getElementById('goal-' + id)?.scrollIntoView({ block: 'center' })
  useEffect(() => {
    if (!loading && reviewId) scrollToGoal(reviewId)
  }, [loading, reviewId])
  const [open, setOpen] = useState({})
  const [confirm, setConfirm] = useState(null) // { title, body, action }
  const toggle = (k) => setOpen((o) => ({ ...o, [k]: !o[k] }))
  const isOpen = (k) => !!open[k]

  const load = async () => {
    const [goalList, taskList, overview] = await Promise.all([
      api.get('/api/goals'), api.get('/api/tasks'), api.get('/api/goals/review-week').catch(() => null),
    ])
    setWeek(overview)
    setGoals(goalList)
    setTasks(taskList)
  }
  useEffect(() => {
    load().catch((error) => setNotice({ text: error.message, error: true }))
      .finally(() => setLoading(false))
  }, [])

  const run = async (operation, feedback) => {
    setNotice(null)
    try {
      await operation()
      await load()
      if (feedback) setNotice({ text: feedback })
    } catch (error) {
      setNotice({ text: error.message, error: true })
    }
  }

  const addGoal = (event) => {
    event.preventDefault()
    if (!goalForm.title.trim()) return
    run(async () => {
      const goal = await api.post('/api/goals', {
        ...goalForm, target: goalForm.tracking === 'plan' ? null : Number(goalForm.target),
        unit: goalForm.tracking === 'numeric' ? goalForm.unit.trim() : null, title: goalForm.title.trim(), deadline: goalForm.deadline || null,
      })
      setGoalForm(EMPTY_GOAL)
      if (goalForm.tracking === 'numeric') setReviewId(goal.id)
      else setNextAction({ id: goal.id, title: '', minutes: 0 })
    })
  }

  const addNextAction = async (event) => {
    event.preventDefault()
    if (!nextAction.title.trim()) return
    setAddingAction(true)
    try {
      await api.post('/api/actions', {
        goal_id: nextAction.id, title: nextAction.title.trim(), minutes: nextAction.minutes,
      })
      await load()
      setAddedGoal(nextAction.id)
      setNextAction(null)
    } catch (error) {
      setNotice({ text: error.message, error: true })
    } finally {
      setAddingAction(false)
    }
  }

  const genYearTasks = async (goalId) => {
    setGenerating(goalId)
    setNotice(null)
    try {
      const r = await api.post('/api/llm/generate-tasks', { goal_id: goalId, granularity: 'year' })
      for (const t of r.tasks) {
        await api.post('/api/tasks', {
          goal_id: goalId, granularity: 'year', title: t.title,
          priority: t.priority || 2, estimate_hours: t.estimate_hours || null,
        })
      }
      setGenMsg((current) => ({ ...current, [goalId]: r.degraded ? 'AI 不可用，已用模板生成子目标' : '子目标已生成，下一步：拆解为月度规划' }))
      await load()
    } catch (error) {
      setNotice({ text: error.message, error: true })
    } finally {
      setGenerating(null)
    }
  }

  const decompose = async (t) => {
    setBusy(t.id)
    setNotice(null)
    try {
      const r = await api.post(`/api/tasks/${t.id}/decompose`)
      const label = t.granularity === 'year' ? '月度规划' : '周任务'
      setNotice({ text: r.degraded
        ? `AI 不可用，已按模板生成 ${r.children.length} 条${label}`
        : `已生成 ${r.children.length} 条${label}` })
      await load()
      setOpen((o) => ({ ...o, [t.id]: true }))
    } catch (error) {
      setNotice({ text: error.message, error: true })
    } finally {
      setBusy(null)
    }
  }

  const setStatus = async (taskId, status) => run(() => api.put(`/api/tasks/${taskId}`, { status }))
  const setGoalStatus = async (goal, status) => run(() => api.put(`/api/goals/${goal.id}`, { status }))

  const confirmDeleteGoal = (goal) => setConfirm({
    title: `删除目标「${goal.title}」？`,
    body: '目标下的任务树会一并删除，已经关联的今日待办会保留但不再归属任何目标。',
    action: () => api.del(`/api/goals/${goal.id}`),
  })
  const confirmDeleteTask = (t) => setConfirm({
    title: `删除${GRANULARITY_CN[t.granularity] || '任务'}「${t.title}」？`,
    body: '它的子任务也会被删除。',
    action: () => api.del(`/api/tasks/${t.id}`),
  })

  const childrenOf = (parentId) =>
    tasks
      .filter((t) => t.parent_task_id === parentId)
      .sort((a, b) => (a.order ?? 0) - (b.order ?? 0) || (a.due_date || '').localeCompare(b.due_date || ''))
  const yearTasksOf = (goalId) =>
    tasks.filter((t) => t.goal_id === goalId && t.granularity === 'year' && !t.parent_task_id)

  // 叶子任务的进度非 0 即 100，和状态徽标重复，只有带下层的任务才显示进度条。
  const TaskRow = ({ t, decomposeLabel }) => {
    const kids = childrenOf(t.id)
    const percent = Math.round(t.progress * 100)
    return (
      <div className="task-row">
        <div className="grow">
          <div className="line">
            <span className={`badge ${STATUS_BADGE(t.status)}`}>{STATUS_LABEL[t.status]}</span>
            <span className="title">{t.title}</span>
          </div>
          {kids.length > 0 && <div className="line">
            <div className="progress" role="img" aria-label={`完成度 ${percent}%`}><div style={{ width: `${percent}%` }} /></div>
            <span className="muted">{percent}%</span>
          </div>}
        </div>
        <div className="ops">
          {t.status !== 'done' && (
            <button type="button" className="text-button" onClick={() => setStatus(t.id, t.status === 'backlog' ? 'doing' : 'done')}>
              {t.status === 'backlog' ? '开始' : '完成'}
            </button>
          )}
          {decomposeLabel && (
            <button type="button" className="text-button" disabled={busy === t.id} onClick={() => decompose(t)}>
              <Icon name="sparkle" />{busy === t.id ? '生成中…' : `拆解为${decomposeLabel}`}
            </button>
          )}
          <button type="button" className="icon-button destructive" aria-label={`删除 ${t.title}`} title="删除"
            onClick={() => confirmDeleteTask(t)}><Icon name="trash" /></button>
        </div>
      </div>
    )
  }

  const TaskNode = ({ t, decomposeLabel, childLabel }) => {
    const kids = childrenOf(t.id)
    const key = String(t.id)
    return (
      <div className="task-node">
        <Disclosure className="task-toggle" open={isOpen(key)} onToggle={() => toggle(key)}
          aria-label={isOpen(key) ? `收起「${t.title}」` : `展开「${t.title}」`} />
        <div className="grow">
          <TaskRow t={t} decomposeLabel={decomposeLabel} />
          {isOpen(key) && (
            <div className="task-children">
              {kids.length === 0 && childLabel && <p className="muted">{childLabel}</p>}
              {t.granularity === 'year' && kids.map((mt) => (
                <TaskNode key={mt.id} t={mt} decomposeLabel={decomposeLabel === '月度规划' ? '周任务' : undefined} />
              ))}
              {t.granularity === 'month' && kids.map((wt) => <TaskNode key={wt.id} t={wt} />)}
              {t.granularity === 'month' && kids.length > 0 &&
                <p className="muted">周任务可在「看板」用「AI 拆解待办」生成每日待办。</p>}
            </div>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="goals-page">
      <Page title="目标" desc="先安排今天能做的一步，再按需要拆解计划。" actions={
        <Link className="btn ghost" to="/board">查看看板</Link>
      }>
      <form className="card row quick-add" onSubmit={addGoal}>
        <input aria-label="目标名称" placeholder="想要实现什么？" value={goalForm.title} required maxLength={256}
          onChange={(e) => setGoalForm({ ...goalForm, title: e.target.value })} />
        <select aria-label="目标领域" value={goalForm.dimension}
          onChange={(e) => setGoalForm({ ...goalForm, dimension: e.target.value })}>
          {Object.entries(DIMENSION_CN).map(([d, label]) => <option key={d} value={d}>{label}</option>)}
        </select>
        <select aria-label="进度计算方式" value={goalForm.tracking}
          onChange={e => setGoalForm({ ...goalForm, tracking: e.target.value, target: '', unit: '' })}>
          <option value="plan">任务与里程碑</option>
          <option value="habit">每周习惯</option>
          <option value="numeric">累计数值</option>
        </select>
        {goalForm.tracking !== 'plan' && <input type="number" required aria-label="目标值"
          placeholder={goalForm.tracking === 'habit' ? '每周几天（1–7）' : '目标数值'}
          min={goalForm.tracking === 'habit' ? 1 : 0.000001}
          step={goalForm.tracking === 'habit' ? 1 : 'any'} max={goalForm.tracking === 'habit' ? 7 : 1e12}
          value={goalForm.target} onChange={e => setGoalForm({ ...goalForm, target: e.target.value })} />}
        {goalForm.tracking === 'numeric' && <input aria-label="目标单位" placeholder="单位，如公里"
          maxLength={16} value={goalForm.unit} onChange={e => setGoalForm({ ...goalForm, unit: e.target.value })} />}
        <DateInput aria-label="截止日期（可空）" className="date-input" value={goalForm.deadline}
          onChange={(e) => setGoalForm({ ...goalForm, deadline: e.target.value })} />
        <button disabled={loading}>添加目标</button>
      </form>

      <Notice notice={notice} />

      {loading && <Loading label="正在加载目标…" />}
      {!loading && !goals.length && <div className="card">
        <EmptyState title="还没有目标">创建第一个目标，就可以为它安排今日待办。</EmptyState>
      </div>}

      {goals.length > 0 && <WeeklyReview initialOpen={params.get('week') === 'next'} reload={load} goals={goals} week={week} onSelect={id => {
        setReviewId(id)
        scrollToGoal(id)
      }} />}
      <div className="card goal-board">
      {goals.map((g) => {
        const gKey = `g-${g.id}`
        const years = yearTasksOf(g.id)
        const hint = deadlineHint(g.deadline)
        // 已完成的目标即使没有任务树也按 100% 显示
        const percent = Math.round((g.status === 'done' ? 1 : g.progress) * 100)
        const overdue = hint?.startsWith('已过期')
        return (
          <div className="goal-row" key={g.id} id={`goal-${g.id}`}>
            <div className="goal-head">
              <Disclosure className="goal-toggle" open={isOpen(gKey)} onToggle={() => toggle(gKey)}>
                <span className="goal-title">{g.title}</span>
                <span className="badge">{DIMENSION_CN[g.dimension] || g.dimension}</span>
                {/* 有树的目标用第二行的进度条表达进度，徽标只在没有树时给步数 */}
                {g.status === 'done'
                  ? <span className="badge green">已完成</span>
                  : g.tracking === 'habit' ? <span className="badge">本周 {g.current_value} / {g.target} 天</span>
                  : g.tracking === 'numeric' ? <span className="badge">{g.current_value} / {g.target} {g.unit}</span>
                  : !g.task_count && <span className="badge">已完成 {g.direct_done ?? 0} / {g.direct_total ?? 0} 步</span>}
              </Disclosure>
              {/* 已完成的目标不再提供「加到今日 / 拆解计划」，只保留重新打开和删除 */}
              <div className="goal-actions">
                <button type="button" className="text-button" aria-expanded={materialsId === g.id}
                  onClick={() => setMaterialsId(materialsId === g.id ? null : g.id)}>
                  {materialsId === g.id ? '收起资料' : '关联资料'}
                </button>
                <button type="button" className="text-button" aria-expanded={reviewId === g.id}
                  onClick={() => setReviewId(reviewId === g.id ? null : g.id)}>
                  {reviewId === g.id ? '收起复盘' : '进度复盘'}
                </button>
                {g.status !== 'done' && <>
                  <button type="button" className="text-button" onClick={() => setNextAction({ id: g.id, title: '', minutes: 0 })}>加到今日</button>
                  <button type="button" className="text-button" disabled={generating === g.id} onClick={() => genYearTasks(g.id)}>
                    <Icon name="sparkle" />{generating === g.id ? '生成中…' : 'AI 拆解计划'}
                  </button>
                </>}
                <MoreMenu label={`「${g.title}」的更多操作`}>
                  {g.status === 'done'
                    ? <MenuItem onClick={() => setGoalStatus(g, 'active')}>重新打开</MenuItem>
                    : <MenuItem onClick={() => setGoalStatus(g, 'done')}>标记完成</MenuItem>}
                  <MenuItem danger onClick={() => confirmDeleteGoal(g)}>删除目标</MenuItem>
                </MoreMenu>
              </div>
            </div>
            <div className="goal-sub">
              {g.status === 'active' && g.gap != null && <span className={g.gap < 0 ? 'badge warn' : 'muted'}>
                {gapText(g.gap)}
              </span>}
              {g.deadline && <span className={`goal-when muted ${overdue ? 'overdue' : ''}`}>
                截止 {formatDate(g.deadline)}{hint && ` · ${hint}`}
              </span>}
              <div className="goal-progress">
                <div className="progress" role="img" aria-label={`进度 ${percent}%`}><div style={{ width: `${percent}%` }} /></div>
                <span className="muted goal-percent">{percent}%</span>
              </div>
            </div>
            {materialsId === g.id && <GoalMaterials goal={g} />}
            {reviewId === g.id && <GoalReview goal={g} reload={load} />}
            {nextAction?.id === g.id && <form className="action-form panel-soft" onSubmit={addNextAction}>
              <input autoFocus aria-label="第一步待办" placeholder="写下一个今天可完成的行动"
                maxLength={256} value={nextAction.title}
                onChange={(e) => setNextAction({ ...nextAction, title: e.target.value })} />
              <select aria-label="第一步预计用时" value={nextAction.minutes}
                onChange={(e) => setNextAction({ ...nextAction, minutes: Number(e.target.value) })}>
                <option value={0}>不限时</option>
                {MINUTES_OPTIONS.map((m) => <option key={m} value={m}>{m} 分钟</option>)}
              </select>
              <button disabled={addingAction || !nextAction.title.trim()}>加入今日</button>
              <button type="button" className="text-button" onClick={() => setNextAction(null)}>取消</button>
            </form>}
            {addedGoal === g.id && <div className="notice" role="status">已添加到今日。 <Link to="/">查看待办 →</Link></div>}
            {genMsg[g.id] && <p className="muted">{genMsg[g.id]}</p>}
            {isOpen(gKey) && (
              <div className="task-tree">
                {years.length === 0 && (
                  <p className="muted">暂无子目标。可直接安排今日待办，也可以用 AI 拆解计划。</p>
                )}
                {years.map((yt) => (
                  <TaskNode key={yt.id} t={yt} decomposeLabel="月度规划"
                    childLabel="暂无月度规划，点上面的「拆解为月度规划」生成。" />
                ))}
              </div>
            )}
          </div>
        )
      })}
      </div>

      <ConfirmModal open={Boolean(confirm)} title={confirm?.title} body={confirm?.body}
        confirm="删除" danger onConfirm={() => { const action = confirm.action; setConfirm(null); run(action) }}
        onCancel={() => setConfirm(null)} />
      </Page>
    </div>
  )
}


function WeeklyReview({ goals, week, onSelect, reload, initialOpen }) {
  const [opened, setOpened] = useState(initialOpen)
  if (!week) return <p className="muted">暂时无法读取近 7 天的复盘记录。</p>
  const counts = Object.values(week)
  const sum = key => counts.reduce((total, item) => total + item[key], 0)
  const active = goals.filter(g => g.status === 'active')
  const gaps = active.filter(g => g.gap < 0)
  const sorted = [...active].sort((a, b) => (a.gap ?? 0) - (b.gap ?? 0))
  return <details className="card review-week" open={initialOpen || undefined} onToggle={event => {
    if (event.target === event.currentTarget && event.currentTarget.open) setOpened(true)
  }}>
    <summary>近 7 天回顾 · {gaps.length} 个目标落后 · 已采纳 {sum('accepted')} 项，完成 {sum('done')} 项</summary>
    <p className="muted">按当前偏差排序，变化量与 7 天前的实际进度比较。已忽略 {sum('ignored')} 项建议。</p>
    {sorted.map(g => {
      const past = week[g.id]
      const actual = Math.round(g.progress * 1000) / 10
      const change = past?.baseline == null ? null : Math.round((actual - past.baseline) * 10) / 10
      const stalled = g.tracking !== 'habit' && actual < 100 && past?.observations.length === 7 &&
        past.observations.every(x => x === actual)
      return <div className="row" key={g.id}>
        <button className="text-button" onClick={() => onSelect(g.id)}>{g.title}</button>
        <span>{actual}%</span>
        <span className={g.gap < 0 ? 'badge warn' : 'muted'}>{gapText(g.gap)}</span>
        <small>{change == null ? '缺少上周同日快照' : `较上周 ${change > 0 ? '+' : ''}${change} 个百分点`}</small>
        {stalled && <span className="badge warn">7 天无变化</span>}
      </div>
    })}
    {opened && <WeeklyPlan week={week} reload={reload} onSelect={onSelect} />}
  </details>
}
