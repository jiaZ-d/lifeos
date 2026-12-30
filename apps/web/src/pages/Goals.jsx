import React, { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api.js'
import { useCompact } from '../lib/useCompact.js'
import { newId } from '../lib/drafts.js'
import WeeklyPlan from '../components/WeeklyPlan.jsx'
import { GoalMaterials } from '../components/GoalLinks.jsx'
import GoalPriorities from '../components/GoalPriorities.jsx'
import './Goals.css'
import GoalReview from '../components/GoalReview.jsx'
import { Page } from '../components/Page.jsx'
import { ConfirmModal, MenuItem, MoreMenu, PromptModal } from '../components/Modal.jsx'
import { Icon } from '../components/Icon.jsx'
import DateInput from '../components/DateInput.jsx'
import { Disclosure } from '../components/Disclosure.jsx'
import { EmptyState, Loading, Notice } from '../components/Feedback.jsx'
import { usePlanDialog } from '../components/PlanDialog.jsx'
import { DIMENSION_CN, GRANULARITY_CN, MINUTES_OPTIONS, deadlineHint, formatDate, gapText } from '../lib/format.js'

const EMPTY_GOAL = { title: '', dimension: 'growth', deadline: '', tracking: 'plan', target: '', unit: '' }
const STATUS_BADGE = (status) => status === 'done' ? 'green' : status === 'doing' ? 'warn' : ''
const STATUS_LABEL = { backlog: '待办', doing: '进行中', done: '完成' }

export default function Goals() {
  const [goals, setGoals] = useState([])
  const [tasks, setTasks] = useState([])
  const [loading, setLoading] = useState(true)
  const compact = useCompact()
  const [creating, setCreating] = useState(false)
  const showCreate = !compact || creating || (!loading && !goals.length)
  const [goalForm, setGoalForm] = useState(EMPTY_GOAL)
  const [notice, setNotice] = useState(null) // { text, error? }
  const [nextAction, setNextAction] = useState(null)
  const [addingAction, setAddingAction] = useState(false)
  const [addedGoal, setAddedGoal] = useState(null)
  const [params] = useSearchParams()
  const selectedId = Number(params.get('goal'))
  const [editingGoal, setEditingGoal] = useState(null)
  const [materialsId, setMaterialsId] = useState(() => Number(params.get('materials')) || null)
  const [reviewId, setReviewId] = useState(() => Number(params.get('review')) || null)
  const [week, setWeek] = useState(null)
  const [guidance, setGuidance] = useState(null)
  const autoIds = guidance?.autoIds || new Set()
  const managing = params.get('manage') === 'auto'
  const selectReview = id => {
    setReviewId(id)
    if (reviewId === id) document.getElementById('goal-review-' + id)?.scrollIntoView({ block: 'start' })
  }
  useEffect(() => {
    if (!loading && materialsId) scrollToGoal(materialsId)
  }, [loading, materialsId])
  const scrollToGoal = id => document.getElementById('goal-' + id)?.scrollIntoView({ block: 'center' })
  useEffect(() => {
    if (!loading && reviewId) {
      const review = document.getElementById('goal-review-' + reviewId)
      review?.focus({ preventScroll: true })
      review?.scrollIntoView({ block: 'start' })
    }
  }, [loading, reviewId])
  const [open, setOpen] = useState({})
  useEffect(() => {
    if (!loading && selectedId) {
      setOpen(state => ({ ...state, ['g-' + selectedId]: true }))
      scrollToGoal(selectedId)
    }
  }, [loading, selectedId])
  const [confirm, setConfirm] = useState(null) // { title, body, action }
  const toggle = (k) => setOpen((o) => ({ ...o, [k]: !o[k] }))
  const isOpen = (k) => !!open[k]

  const load = async () => {
    const { goals: goalList, tasks: taskList, week: overview, date, priorities, auto_plan_goal_ids: ids } =
      await api.get('/api/goals/workspace?priorities=true')
    setGuidance({ date, priorities, autoIds: new Set(ids) })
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
      setCreating(false)
      setNotice({ text: '已保存目标「' + goal.title + '」。' })
    })
  }

  const addNextAction = async (event) => {
    event.preventDefault()
    if (!nextAction.title.trim()) return
    setAddingAction(true)
    try {
      const created = await api.post('/api/actions', {
        request_id: nextAction.requestId,
        goal_id: nextAction.id, title: nextAction.title.trim(), minutes: nextAction.minutes,
      })
      setAddedGoal({ id: nextAction.id, action: created.id })
      setNextAction(null)
      await load()
    } catch (error) {
      setNotice({ text: error.message, error: true })
    } finally {
      setAddingAction(false)
    }
  }

  const plan = usePlanDialog({ reload: load, setNotice, reveal: ({ source, kind }) =>
    setOpen(state => ({ ...state, [kind === 'year' ? 'g-' + source.id : source.id]: true })) })

  const setStatus = async (task, status) => run(() => api.put(`/api/tasks/${task.id}`, { status, version: task.version }))
  const changeStatus = async (goal, status) => {
    await api.put(`/api/goals/${goal.id}`, { status, version: goal.version })
    if (nextAction?.id === goal.id) setNextAction(null)
    if (reviewId === goal.id) setReviewId(null)
  }
  const pauseGoal = goal => setConfirm({
    title: `暂停目标「${goal.title}」？`,
    body: autoIds.has(goal.id)
      ? '暂停会同时取消自动安排授权，恢复目标后需重新授权。已排好的待办、进度与历史会保留。'
      : '已排好的待办、进度与历史会保留，可随时恢复目标。',
    label: '暂停目标',
    action: () => changeStatus(goal, 'paused'),
  })
  const setAutomatic = (goal, enabled) => {
    const apply = () => api.put('/api/goals/' + goal.id + '/auto-plan', { enabled, version: goal.version })
    if (!enabled) {
      return run(apply, '已关闭「' + goal.title + '」的自动安排，已有待办已保留。')
    }
    setConfirm({
      title: '长期授权自动安排「' + goal.title + '」？',
      body: <>从明天起，每天凌晨 2 点后在本机检查。只从这个目标已有的周任务中挑选，不创建子任务，也不调用 AI。
        <br /><br />所有授权目标合计每天最多新增 1 条。当日已有 3 条待做、时间不足、目标有未处理待办或对应周成果已交付时会跳过。
        <br /><br />可随时关闭。暂停或完成目标时授权失效，已有待办会保留。</>,
      label: '确认授权',
      action: apply,
      feedback: '已授权「' + goal.title + '」，明天起生效。可在目标旁随时关闭。',
    })
  }
  const showPlan = goal => {
    if (!goal.task_count) return plan.open(goal, 'year')
    setOpen(state => ({ ...state, ['g-' + goal.id]: true }))
    requestAnimationFrame(() => scrollToGoal(goal.id))
  }

  const saveGoal = async () => {
    const { id, title, dimension, deadline, version } = editingGoal
    if (!title.trim()) throw new Error('请填写目标名称。')
    await api.put(`/api/goals/${id}`, { title: title.trim(), dimension, deadline: deadline || null, version })
    setEditingGoal(null)
    if (reviewId === id) setReviewId(null)
    await load().catch(() => setNotice({ text: '目标已保存，请刷新查看最新内容。' }))
  }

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

  const { roots, children } = useMemo(() => {
    const roots = new Map()
    const children = new Map()
    for (const t of tasks) {
      const map = t.parent_task_id ? children : roots
      const id = t.parent_task_id || t.goal_id
      if (!map.has(id)) map.set(id, [])
      map.get(id).push(t)
    }
    for (const group of children.values()) {
      group.sort((a, b) => (a.order ?? 0) - (b.order ?? 0) || (a.due_date || '').localeCompare(b.due_date || ''))
    }
    return { roots, children }
  }, [tasks])
  const rootsOf = goalId => roots.get(goalId) || []

  const renderTask = (t, active) => {
    const kids = children.get(t.id) || []
    const key = String(t.id)
    const percent = Math.round(t.progress * 100)
    const next = { year: 'month', month: 'week', week: 'action' }[t.granularity]
    return (
      <div className="task-node" key={t.id}>
        {kids.length > 0 && <Disclosure className="task-toggle" open={isOpen(key)} onToggle={() => toggle(key)}
          aria-label={isOpen(key) ? `收起「${t.title}」` : `展开「${t.title}」`} />}
        <div className="grow">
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
              {t.sessions_done > 0 && <small className="muted">已推进 {t.sessions_done} 次{active && t.status !== 'done' && !kids.length && ' · 交付后请点完成'}</small>}
              {t.needs_confirmation && t.status !== 'done' && <small className="muted">已退回，保留原有步骤记录</small>}
            </div>
            {active && <div className="ops">
              {!kids.length && <button type="button" className="text-button"
                onClick={() => setStatus(t, { backlog: 'doing', doing: 'done', done: 'backlog' }[t.status])}>
                {{ backlog: '开始', doing: '完成', done: '退回' }[t.status]}
              </button>}
              {next && t.status !== 'done' && <button type="button" className="text-button" onClick={() => plan.open(t, next)}>
                <Icon name="sparkle" />{next === 'action' ? 'AI 拆解待办' : '拆解为' + GRANULARITY_CN[next]}
              </button>}
              <button type="button" className="icon-button destructive" aria-label={`删除 ${t.title}`} title="删除"
                onClick={() => confirmDeleteTask(t)}><Icon name="trash" /></button>
            </div>}
          </div>
          {isOpen(key) && kids.length > 0 && <div className="task-children">
            {kids.map(child => renderTask(child, active))}
          </div>}
        </div>
      </div>
    )
  }

  return (
    <div className="goals-page">
      <Page title="目标" desc={compact && goals.length ? null : '先定本月方向，再选本周成果。需要时再拆解计划。'} actions={
        <>
          {compact && goals.length > 0 && <button type="button" aria-expanded={creating}
            onClick={() => setCreating(value => !value)}>{creating ? '收起新建' : '新建目标'}</button>}
          {plan.historyButton}
          <Link className="btn ghost" to="/board">查看看板</Link>
        </>
      }>
      {showCreate && <form className="card row quick-add" onSubmit={addGoal} onChange={() => setCreating(true)}>
        <input autoFocus={compact && creating} aria-label="目标名称" placeholder="想要实现什么？" value={goalForm.title} required maxLength={256}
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
        <button disabled={loading || !goalForm.title.trim()}>添加目标</button>
      </form>}

      {plan.dialog}
      <Notice notice={notice} />

      {loading && <Loading label="正在加载目标…" />}
      {!loading && !goals.length && <div className="card">
        <EmptyState title="还没有目标">先写下想实现的目标，之后可查看本月和本周的优先建议。</EmptyState>
      </div>}

      {managing && <section className="card auto-settings" aria-label="自动安排授权">
        <h2>自动安排授权 · {autoIds.size} 个目标</h2>
        <p className="muted">仅从已授权目标的周任务中挑选，所有目标合计每天最多 1 条。关闭后已有待办会保留。</p>
        {goals.filter(g => autoIds.has(g.id)).map(g => <div className="section-heading" key={g.id}>
          <strong>{g.title}</strong>
          <button type="button" className="ghost" onClick={() => setAutomatic(g, false)}>关闭自动安排</button>
        </div>)}
        <Link className="inline-link" to="/goals">返回全部目标 →</Link>
      </section>}
      {goals.length > 0 && <div className="card goal-guidance">
        <GoalPriorities data={guidance?.priorities} day={guidance?.date} goals={goals} compact={compact}
          initialPeriod={params.get('priority')} onReview={selectReview} onPlan={showPlan}
          onSaved={() => load().catch(() => setNotice({ text: '已保存，请刷新查看最新建议。' }))} />
        <WeeklyReview initialOpen={params.get('week') === 'next'} reload={load} goals={goals} week={week} onSelect={selectReview} />
      </div>}
      {goals.length > 0 && <div className="card goal-board">
      {goals.map((g) => {
        const gKey = `g-${g.id}`
        const roots = rootsOf(g.id)
        const hint = deadlineHint(g.deadline)
        // 已完成的目标即使没有任务树也按 100% 显示
        const percent = Math.round((g.status === 'done' ? 1 : g.progress) * 100)
        const overdue = hint?.startsWith('已过期')
        const Secondary = compact ? MenuItem : 'button'
        const materials = <Secondary type="button" className="text-button" aria-expanded={materialsId === g.id}
          onClick={() => setMaterialsId(materialsId === g.id ? null : g.id)}>
          {materialsId === g.id ? '收起资料' : '关联资料'}
        </Secondary>
        const automatic = autoIds.has(g.id)
        return (
          <div className={'goal-row' + (selectedId === g.id ? ' goal-selected' : '')} key={g.id} id={`goal-${g.id}`}>
            <div className="goal-head">
              <Disclosure className="goal-toggle" open={isOpen(gKey)} onToggle={() => toggle(gKey)}>
                <span className="goal-title">{g.title}</span>
                {g.priority_month && <span className="badge primary">本月重点</span>}
                {g.dimension && <span className="badge">{DIMENSION_CN[g.dimension] || g.dimension}</span>}
                {/* 有树的目标用第二行的进度条表达进度，徽标只在没有树时给步数 */}
                {g.status === 'done'
                  ? <span className="badge green">已完成</span>
                  : g.status === 'paused' ? <span className="badge warn">已暂停</span>
                  : g.tracking === 'habit' ? <span className="badge">本周 {g.current_value} / {g.target} 天</span>
                  : g.tracking === 'numeric' ? <span className="badge">{g.current_value} / {g.target} {g.unit}</span>
                  : !g.task_count && <span className="badge">已完成 {g.direct_done ?? 0} / {g.direct_total ?? 0} 步</span>}
              </Disclosure>
              <div className="goal-actions">
                {!compact && materials}
                <button type="button" className="text-button" aria-expanded={reviewId === g.id}
                  aria-controls={reviewId === g.id ? 'goal-review-' + g.id : undefined}
                  onClick={() => setReviewId(reviewId === g.id ? null : g.id)}>
                  {reviewId === g.id ? '收起复盘' : '进度复盘'}
                </button>
                {g.status === 'active' && <button type="button" className={compact ? 'ghost' : 'text-button'}
                  id={'goal-add-' + g.id} aria-expanded={nextAction?.id === g.id}
                  onClick={e => {
                    if (nextAction?.id === g.id) e.currentTarget.closest('.goal-row').querySelector('.action-form input')?.focus()
                    else setNextAction({ id: g.id, title: '', minutes: 0, requestId: newId() })
                  }}>加到今日</button>}
                  <MoreMenu label={`「${g.title}」的更多操作`}>
                  {compact && materials}
                  {g.status === 'active' && <MenuItem icon="sparkle" onClick={() => plan.open(g, 'year')}>AI 拆解计划</MenuItem>}
                {g.status === 'active' && !automatic &&
                  <MenuItem onClick={() => setAutomatic(g, true)}>授权自动安排</MenuItem>}
                  <MenuItem onClick={() => setEditingGoal({ ...g, deadline: formatDate(g.deadline) })}>编辑目标</MenuItem>
                  {g.status === 'active' ? <>
                    <MenuItem onClick={() => pauseGoal(g)}>暂停目标</MenuItem>
                    <MenuItem onClick={() => run(() => changeStatus(g, 'done'))}>标记完成</MenuItem>
                  </> : <MenuItem onClick={() => run(() => changeStatus(g, 'active'))}>
                    {g.status === 'paused' ? '恢复目标' : '重新打开'}
                  </MenuItem>}
                  <MenuItem danger onClick={() => confirmDeleteGoal(g)}>删除目标</MenuItem>
                </MoreMenu>
              </div>
            </div>
            {automatic && !managing && <div className="automatic-goal row">
            <span className="badge primary">自动安排中</span>
            <span className="muted">仅已有周任务 · 全部目标合计每天最多 1 条</span>
            <button type="button" className="text-button" onClick={() => setAutomatic(g, false)}>关闭自动安排</button>
          </div>}
          {reviewId !== g.id && <div className="goal-sub">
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
            </div>}
            {g.tracking === 'plan' && g.task_count > 0 && g.direct_total > 0 &&
              <small className="muted">直接安排的步骤已完成 {g.direct_done} / {g.direct_total}。上方进度按任务树计算。</small>}
            {g.tracking === 'plan' && g.status === 'active' && g.progress === 1 &&
              <small className="muted">计划已全部完成。交付后可在更多操作里标记目标完成。</small>}
            {materialsId === g.id && <GoalMaterials goal={g} />}
            {reviewId === g.id && <GoalReview goal={g} reload={load} />}
            {nextAction?.id === g.id && <form className="action-form panel-soft" onSubmit={addNextAction}>
              <input autoFocus aria-label="第一步待办" placeholder="写下一个今天可完成的行动"
                maxLength={256} value={nextAction.title}
                disabled={addingAction} onChange={(e) => setNextAction({ ...nextAction, title: e.target.value, requestId: newId() })} />
              <select aria-label="第一步预计用时" value={nextAction.minutes}
                disabled={addingAction} onChange={(e) => setNextAction({ ...nextAction, minutes: Number(e.target.value), requestId: newId() })}>
                <option value={0}>不限时</option>
                {MINUTES_OPTIONS.map((m) => <option key={m} value={m}>{m} 分钟</option>)}
              </select>
              <button disabled={addingAction || !nextAction.title.trim()}>加入今日</button>
              <button type="button" className="text-button" onClick={() => setNextAction(null)}>取消</button>
            </form>}
            {addedGoal?.id === g.id && <div className="notice" role="status">已添加到今日。
              <Link data-return-focus={'goal-add-' + g.id} to={'/#today-action-' + addedGoal.action}>查看待办 →</Link>
            </div>}
            {isOpen(gKey) && (
              <div className="task-tree">
                {g.status === 'paused' && <p className="muted">目标已暂停。已安排的待办和历史记录仍会保留。</p>}
                {roots.length === 0 && g.status === 'active' && (
                  <p className="muted">还没有子目标。需要时可在更多操作中预览拆解计划。</p>
                )}
                {roots.length > 0 && g.status === 'active' && <Link to={'/board?goal=' + g.id}>在看板查看相关任务 →</Link>}
                {roots.map(t => renderTask(t, g.status === 'active'))}
              </div>
            )}
          </div>
        )
      })}
      </div>}

      {editingGoal && <PromptModal open title="编辑目标" confirm="保存目标" onSubmit={saveGoal} onClose={() => setEditingGoal(null)}>
        <label className="field">目标名称
          <input autoFocus required maxLength={256} value={editingGoal.title} onChange={e => setEditingGoal({ ...editingGoal, title: e.target.value })} />
        </label>
        <label className="field">维度
          <select value={editingGoal.dimension || ''} onChange={e => setEditingGoal({ ...editingGoal, dimension: e.target.value || null })}>
            <option value="">未分类</option>
            {Object.entries(DIMENSION_CN).map(([d, label]) => <option key={d} value={d}>{label}</option>)}
          </select>
        </label>
        <label className="field">截止日期
          <DateInput aria-label="修改目标截止日期" value={editingGoal.deadline} onChange={e => setEditingGoal({ ...editingGoal, deadline: e.target.value })} />
        </label>
      </PromptModal>}
      <ConfirmModal open={Boolean(confirm)} title={confirm?.title} body={confirm?.body}
        confirm={confirm?.label || '删除'} danger={!confirm?.label}
        onConfirm={async () => {
          await run(confirm.action, confirm.feedback)
          setConfirm(null)
        }}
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
  return <details className="review-week" open={initialOpen || undefined} onToggle={event => {
    if (event.target === event.currentTarget && event.currentTarget.open) setOpened(true)
  }}>
    <summary>近 7 天回顾 · {gaps.length ? gaps.length + ' 个目标落后' : '暂无落后目标'}
      {sum('accepted') > 0 && <span> · 已采纳 {sum('accepted')} 项，完成 {sum('done')} 项</span>}</summary>
    <p className="muted">已忽略 {sum('ignored')} 项建议。按当前偏差排序，变化量与 7 天前的实际进度比较。</p>
    {sorted.map(g => {
      const past = week[g.id]
      const actual = Math.round(g.progress * 1000) / 10
      const change = past?.baseline == null || past.comparison_gap ? null : Math.round((actual - past.baseline) * 10) / 10
      const stalled = !past?.observations_changed && g.tracking !== 'habit' && actual < 100 && past?.observations.length === 7 &&
        past.observations.every(x => x === actual)
      return <div className="row" key={g.id}>
        <button className="text-button" onClick={() => onSelect(g.id)}>{g.title}</button>
        <span>{actual}%</span>
        <span className={g.gap < 0 ? 'badge warn' : 'muted'}>{gapText(g.gap)}</span>
        <small>{change == null ? past?.comparison_gap || '缺少上周同日快照' : `较上周 ${change > 0 ? '+' : ''}${change} 个百分点`}</small>
        {stalled && <span className="badge warn">7 天无变化</span>}
      </div>
    })}
    {opened && <WeeklyPlan week={week} reload={reload} onSelect={onSelect} />}
  </details>
}
