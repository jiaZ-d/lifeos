import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import { Page } from '../components/Page.jsx'
import { Icon } from '../components/Icon.jsx'
import { Segmented } from '../components/Segmented.jsx'
import { ConfirmModal, MenuItem, MoreMenu, PromptModal } from '../components/Modal.jsx'
import { Field } from '../components/Field.jsx'
import DateInput from '../components/DateInput.jsx'
import { Loading, Notice } from '../components/Feedback.jsx'
import { formatDate } from '../lib/format.js'

const COLUMNS = [['backlog', '未开始'], ['doing', '进行中'], ['done', '已完成']]
const DIMENSIONS = [['goal', '目标'], ['sub', '子目标'], ['month', '月度规划'], ['week', '周任务']]
const DIMENSION_CN = Object.fromEntries(DIMENSIONS)
const GRAN_OF = { goal: 'year', sub: 'year', month: 'month', week: 'week' }
const PRIORITY_CN = { 1: '高优先', 3: '低优先' } // 2 是默认值，不额外标注
const EMPTY_FORM = { title: '', due: '', priority: 2 }

export default function Board() {
  const [dimension, setDimension] = useState('week')
  const [board, setBoard] = useState(null)
  const [busy, setBusy] = useState(null)
  const [notice, setNotice] = useState(null) // { text, error? }
  // 新建/编辑共用一个弹窗：editing 为 null 时是新建
  const [formOpen, setFormOpen] = useState(false)
  const [editing, setEditing] = useState(null)
  const [form, setForm] = useState(EMPTY_FORM)
  const [deleting, setDeleting] = useState(null)

  useEffect(() => {
    let active = true
    setBoard(null)
    api.get(`/api/board?dimension=${dimension}`).then((result) => {
      if (active) setBoard(result)
    }).catch((error) => {
      if (active) setNotice({ text: error.message, error: true })
    })
    return () => { active = false }
  }, [dimension])

  const refresh = async () => setBoard(await api.get(`/api/board?dimension=${dimension}`))

  const guard = async (operation, feedback) => {
    setNotice(null)
    try {
      await operation()
      await refresh()
      if (feedback) setNotice({ text: feedback })
    } catch (error) {
      setNotice({ text: error.message, error: true })
    }
  }

  const move = (card, to) => guard(() => api.put(`/api/tasks/${card.id}`, { status: to }))

  const openAdd = () => {
    setEditing(null)
    setForm(EMPTY_FORM)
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
    if (editing) {
      await api.put(`/api/tasks/${editing.id}`, payload)
      await refresh()
      setFormOpen(false)
      setNotice({ text: '已保存修改。' })
    } else {
      await api.post('/api/tasks', { granularity: GRAN_OF[dimension], ...payload })
      await refresh()
      setFormOpen(false)
      setNotice({ text: `已在「${DIMENSION_CN[dimension]}」添加。` })
    }
  }

  const removeCard = () => {
    const card = deleting
    setDeleting(null)
    guard(async () => {
      await api.del(`/api/tasks/${card.id}`)
      return '已删除。'
    })
  }

  const genActions = async (card) => {
    setBusy(card.id)
    await guard(async () => {
      const r = await api.post('/api/llm/generate-actions', { task_id: card.id })
      for (const a of r.actions) {
        await api.post('/api/actions', { task_id: card.id, title: a.title, minutes: a.minutes ?? 30 })
      }
      return r.degraded ? 'AI 不可用，已用模板拆解' : `已拆解为 ${r.actions.length} 个每日待办`
    })
    setBusy(null)
  }

  const decompose = async (card, target) => {
    setBusy(card.id)
    await guard(async () => {
      const r = await api.post(`/api/tasks/${card.id}/decompose`)
      return r.degraded
        ? `AI 不可用，已按模板生成 ${r.children.length} 条${target}（时间顺序、循序渐进）`
        : `已生成 ${r.children.length} 条${target}`
    })
    setBusy(null)
  }

  return (
    <Page title="看板" desc="切换计划层级，查看进展与下一步。">
      <div className="toolbar">
        <Segmented label="计划层级" options={DIMENSIONS} value={dimension} onChange={setDimension} />
        {dimension !== 'goal' && (
          <button type="button" onClick={openAdd}>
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
          {COLUMNS.map(([key, label]) => (
            <div className="col" key={key}>
              <div className="kanban-col-head">{label}<span className="badge">{board.columns[key].length}</span></div>
              {board.columns[key].map((c) => {
                // 目标层级的卡片全部由下层推导，不必逐张标注；
                // 叶子任务的进度非 0 即 100，和所在列重复，不显示进度条。
                const derived = c.derived && dimension !== 'goal'
                const manual = !c.derived && dimension !== 'goal'
                const active = manual && key !== 'done'
                return (
                  <div className="kcard" key={c.id}>
                    <div className="kcard-head">
                      <b>{c.title}</b>
                      {derived
                        ? <span className="badge">由下层推导</span>
                        : PRIORITY_CN[c.priority] && <span className="badge">{PRIORITY_CN[c.priority]}</span>}
                    </div>
                    {c.parent_title && <div className="muted kcard-parent">↳ {c.parent_title}</div>}
                    {(c.derived || dimension === 'goal') && <div className="progress" role="img"
                      aria-label={`完成度 ${Math.round((c.progress || 0) * 100)}%`}>
                      <div style={{ width: `${(c.progress || 0) * 100}%` }} /></div>}
                    {c.due_date && <div className="muted">截止 {formatDate(c.due_date)}</div>}
                    {manual && <div className="ops">
                      {key === 'backlog' && <button type="button" className="text-button" onClick={() => move(c, 'doing')}>开始</button>}
                      {key === 'doing' && <button type="button" className="text-button" onClick={() => move(c, 'done')}>完成</button>}
                      {key === 'done' && <button type="button" className="text-button" onClick={() => move(c, 'backlog')}>退回</button>}
                      {active && dimension === 'week' && (
                        <button type="button" className="text-button" disabled={busy === c.id} onClick={() => genActions(c)}>
                          <Icon name="sparkle" />{busy === c.id ? '拆解中…' : 'AI 拆解待办'}
                        </button>)}
                      {active && dimension === 'month' && (
                        <button type="button" className="text-button" disabled={busy === c.id} onClick={() => decompose(c, '周任务')}>
                          <Icon name="sparkle" />{busy === c.id ? '生成中…' : '拆解为周任务'}
                        </button>)}
                      {active && dimension === 'sub' && (
                        <button type="button" className="text-button" disabled={busy === c.id} onClick={() => decompose(c, '月度规划')}>
                          <Icon name="sparkle" />{busy === c.id ? '生成中…' : '拆解为月度规划'}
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
