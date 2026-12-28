import React, { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useViewChoice } from '../lib/usePagePosition.js'
import { api } from '../api.js'
import { GoalField } from '../components/GoalLinks.jsx'
import { Page } from '../components/Page.jsx'
import { Icon } from '../components/Icon.jsx'
import { Segmented } from '../components/Segmented.jsx'
import { ConfirmModal, MenuItem, MoreMenu, PromptModal } from '../components/Modal.jsx'
import { Field } from '../components/Field.jsx'
import DateInput from '../components/DateInput.jsx'
import { Loading, Notice } from '../components/Feedback.jsx'
import { usePlanDialog } from '../components/PlanDialog.jsx'
import { formatDate } from '../lib/format.js'

const COLUMNS = [['backlog', '未开始'], ['doing', '进行中'], ['done', '已完成']]
const DIMENSIONS = [['goal', '目标'], ['sub', '子目标'], ['month', '月度规划'], ['week', '周任务']]
const DIMENSION_CN = Object.fromEntries(DIMENSIONS)
const GRAN_OF = { goal: 'year', sub: 'year', month: 'month', week: 'week' }
const PRIORITY_CN = { 1: '高优先', 3: '低优先' } // 2 是默认值，不额外标注
const EMPTY_FORM = { title: '', due: '', priority: 2, goal: null, parent: null }

export default function Board() {
  const [dimension, setDimension] = useViewChoice('dimension', 'week')
  const [board, setBoard] = useState(null)
  const [params, setParams] = useSearchParams()
  const filter = Number(params.get('goal')) || null
  const [goals, setGoals] = useState([])
  const [parents, setParents] = useState([])
  const activeGoals = goals?.filter(g => g.status === 'active')
  const byGoal = new Map(goals?.map(g => [g.id, g]))
  const url = '/api/board?dimension=' + dimension + (filter ? '&goal_id=' + filter : '')
  const [notice, setNotice] = useState(null) // { text, error? }
  // 新建/编辑共用一个弹窗：editing 为 null 时是新建
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState(EMPTY_FORM)
  const [deleting, setDeleting] = useState(null)

  useEffect(() => {
    let live = true
    api.get('/api/goals/options').then(items => { if (live) setGoals(items) })
      .catch(() => { if (live) setGoals(null) })
    return () => { live = false }
  }, [formOpen])

  useEffect(() => {
    if (!formOpen || editing || dimension === 'sub') return
    let live = true
    setParents([])
    api.get('/api/tasks').then(tasks => {
      if (live) setParents(tasks.filter(t => t.status !== 'done' && (t.granularity === 'year' ||
        (dimension === 'week' && t.granularity === 'month'))))
    }).catch(() => { if (live) setParents(null) })
    return () => { live = false }
  }, [dimension, formOpen, editing])

  useEffect(() => {
    let active = true
    setBoard(null)
    api.get(url).then((result) => {
      if (active) setBoard(result)
    }).catch((error) => {
      if (active) setNotice({ text: error.message, error: true })
    })
    return () => { active = false }
  }, [url])

  const refresh = async () => setBoard(await api.get(url))

  const guard = async (operation) => {
    setNotice(null)
    try {
      const feedback = await operation()
      await refresh()
      if (typeof feedback === 'string') setNotice({ text: feedback })
    } catch (error) {
      setNotice({ text: error.message, error: true })
    }
  }

  const move = (card, to) => guard(() => api.put(`/api/tasks/${card.id}`, { status: to, version: card.version }))

  const openAdd = () => {
    setEditing(null)
    setForm({ ...EMPTY_FORM, goal: filter })
    setFormOpen(true)
  }

  const openEdit = (card) => {
    setEditing(card)
    // 后端的 due_date 带时间部分（…T00:00:00），日期输入框只认 YYYY-MM-DD
    setForm({ title: card.title, due: formatDate(card.due_date), priority: card.priority ?? 2 })
    setFormOpen(true)
  }

  const submitForm = async () => {
    const payload = { title: form.title.trim(), priority: form.priority, due_date: form.due || null }
    if (!payload.title) throw new Error('请填写任务标题。')
    if (editing) {
      await api.put(`/api/tasks/${editing.id}`, { ...payload, version: editing.version })
      await refresh()
      setFormOpen(false)
      setNotice({ text: '已保存修改。' })
    } else {
      await api.post('/api/tasks', { granularity: GRAN_OF[dimension], goal_id: form.goal, parent_task_id: form.parent, ...payload })
      setFormOpen(false)
      if (filter && filter !== form.goal) setParams(form.goal ? { goal: form.goal } : {})
      else {
        try { await refresh() } catch { setNotice({ text: '已添加，刷新后可查看新任务。' }); return }
      }
      setNotice({ text: `已在「${DIMENSION_CN[dimension]}」添加。` })
    }
  }

  const removeCard = async () => {
    const card = deleting
    await guard(async () => {
      await api.del(`/api/tasks/${card.id}`)
      return '已删除。'
    })
    setDeleting(null)
  }

  const plan = usePlanDialog({ reload: refresh, setNotice })

  return (
    <Page title="看板" desc="切换计划层级，查看进展与下一步。" actions={plan.historyButton}>
      {plan.dialog}
      <div className="toolbar">
        <Segmented label="计划层级" options={DIMENSIONS} value={dimension} onChange={setDimension} />
        {(goals?.length > 0 || filter) && <select aria-label="按目标筛选" value={filter || ''}
          onChange={e => setParams(e.target.value ? { goal: e.target.value } : {})}>
          <option value="">全部目标</option>
          {filter && !byGoal.has(filter) && <option value={filter}>已选目标</option>}
          {goals?.map(g => <option key={g.id} value={g.id}>{g.title}{g.status === 'paused' ? '（已暂停）' : ''}</option>)}
        </select>}
        {dimension !== 'goal' && (
          <button type="button" disabled={!!filter && byGoal.get(filter)?.status !== 'active'} onClick={openAdd}>
            <Icon name="plus" />新建{DIMENSION_CN[dimension]}
          </button>
        )}
      </div>

      <Notice notice={notice} />

      {dimension === 'goal' && board?.dimension === dimension && (
        <p className="muted toolbar-hint">目标所在列由下层任务推导，推进下层的子目标或规划后自动移动。目标的添加和修改在「目标」页进行。</p>
      )}

      {!board && <Loading label="正在加载看板…" />}
      {board?.dimension === dimension && (
        <div className="kanban">
          {COLUMNS.some(([key]) => board.columns[key].length >= 3) &&
            <div className="column-jumps" role="group" aria-label="定位看板列">
              {COLUMNS.map(([key, label]) => <button key={key} type="button" className="text-button"
                aria-controls={'column-' + key} onClick={() => {
                  const column = document.getElementById('column-' + key)
                  column.focus({ preventScroll: true })
                  column.scrollIntoView({ block: 'start' })
                }}>{label} <span>{board.columns[key].length}</span></button>)}
            </div>}
          {COLUMNS.map(([key, label]) => (
            <div className="col" key={key} id={'column-' + key} role="group" aria-label={label} tabIndex={-1}>
              <div className="kanban-col-head">{label}<span className="badge">{board.columns[key].length}</span></div>
              {board.columns[key].map((c) => {
                // 目标层级的卡片全部由下层推导，不必逐张标注；
                // 叶子任务的进度非 0 即 100，和所在列重复，不显示进度条。
                const derived = c.derived && dimension !== 'goal'
                const manual = !c.derived && dimension !== 'goal'
                const owner = byGoal.get(c.goal_id)
                const active = manual && key !== 'done' && (!owner || owner.status === 'active')
                return (
                  <div className="kcard" key={c.id}>
                    <div className="kcard-head">
                      <b>{c.title}</b>
                      {derived
                        ? <span className="badge">由下层推导</span>
                        : PRIORITY_CN[c.priority] && <span className="badge">{PRIORITY_CN[c.priority]}</span>}
                    </div>
                    {owner && <Link className="inline-link" to={'/goals?goal=' + owner.id}>
                      {dimension === 'goal' ? '查看目标' : owner.title}{owner.status === 'paused' ? ' · 已暂停'
                        : owner.status === 'done' ? ' · 目标已完成' : dimension === 'goal' && key === 'done' ? ' · 计划已完成，待确认交付' : ''}
                    </Link>}
                    {c.parent_title && <div className="muted kcard-parent">↳ {c.parent_title}</div>}
                    {c.sessions_done > 0 && <small className="muted">已推进 {c.sessions_done} 次{active && ' · 交付后请点完成'}</small>}
                    {c.needs_confirmation && key !== 'done' && <small className="muted">已退回，保留原有步骤记录</small>}
                    {(c.derived || dimension === 'goal') && <div className="progress" role="img"
                      aria-label={`完成度 ${Math.round((c.progress || 0) * 100)}%`}>
                      <div style={{ width: `${(c.progress || 0) * 100}%` }} /></div>}
                    {c.due_date && <div className="muted">截止 {formatDate(c.due_date)}</div>}
                    {manual && <div className="ops">
                      {key === 'backlog' && <button type="button" className="text-button" onClick={() => move(c, 'doing')}>开始</button>}
                      {key === 'doing' && <button type="button" className="text-button" onClick={() => move(c, 'done')}>完成</button>}
                      {key === 'done' && <button type="button" className="text-button" onClick={() => move(c, 'backlog')}>退回</button>}
                      {active && dimension === 'week' && (
                        <button type="button" className="text-button" onClick={() => plan.open(c, 'action')}>
                          <Icon name="sparkle" />AI 拆解待办
                        </button>)}
                      {active && dimension === 'month' && (
                        <button type="button" className="text-button" onClick={() => plan.open(c, 'week')}>
                          <Icon name="sparkle" />拆解为周任务
                        </button>)}
                      {active && dimension === 'sub' && (
                        <button type="button" className="text-button" onClick={() => plan.open(c, 'month')}>
                          <Icon name="sparkle" />拆解为月度规划
                        </button>)}
                      <MoreMenu label={`「${c.title}」的更多操作`}>
                        <MenuItem onClick={() => openEdit(c)}>修改</MenuItem>
                        <MenuItem danger onClick={() => setDeleting(c)}>删除</MenuItem>
                      </MoreMenu>
                    </div>}
                  </div>
                )
              })}
              {board.columns[key].length === 0 && <p className="muted kanban-empty">暂无卡片</p>}
            </div>
          ))}
        </div>
      )}

      <PromptModal open={formOpen} title={editing ? `修改${DIMENSION_CN[dimension]}` : `新建${DIMENSION_CN[dimension]}`}
        description={editing?.title} confirm={editing ? '保存修改' : '添加'}
        onSubmit={submitForm} onClose={() => setFormOpen(false)}>
        <Field label="标题">
          <input autoFocus required maxLength={256} value={form.title}
            onChange={(e) => setForm({ ...form, title: e.target.value })} />
        </Field>
        {!editing && <>
          <GoalField goals={activeGoals ?? null} value={form.goal}
            onChange={goal => setForm({ ...form, goal, parent: null })} />
          {byGoal.get(form.goal)?.tracking === 'plan' && !byGoal.get(form.goal)?.task_count &&
            byGoal.get(form.goal)?.direct_total > 0 &&
            <small className="muted">添加后按任务树计算进度。直接完成的步骤会单独保留。</small>}
          {dimension !== 'sub' && (parents ? <Field label="上级任务">
            <select aria-label="上级任务" value={form.parent || ''}
              onChange={e => setForm({ ...form, parent: Number(e.target.value) || null })}>
              <option value="">独立任务</option>
              {parents.filter(t => t.goal_id === form.goal).map(t =>
                <option value={t.id} key={t.id}>{t.granularity === 'year' ? '子目标' : '月度规划'} · {t.title}</option>)}
            </select>
          </Field> : <small role="alert">暂时无法读取上级任务，可独立新建。</small>)}
        </>}
        <div className="field">
          <span className="field-label">优先级</span>
          <Segmented label="优先级" options={[['1', '高'], ['2', '默认'], ['3', '低']]}
            value={String(form.priority)} onChange={(v) => setForm({ ...form, priority: +v })} />
        </div>
        <Field label="截止日期" hint="可空">
          <DateInput className="date-input" value={form.due}
            onChange={(e) => setForm({ ...form, due: e.target.value })} />
        </Field>
      </PromptModal>

      <ConfirmModal open={Boolean(deleting)} title={`删除${DIMENSION_CN[dimension]}「${deleting?.title}」？`}
        body="它的子任务也会被删除，已关联的今日待办会保留。" confirm="删除" danger
        onConfirm={removeCard} onCancel={() => setDeleting(null)} />
    </Page>
  )
}
