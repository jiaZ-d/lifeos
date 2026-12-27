import React, { useState } from 'react'
import { api } from '../api.js'
import { newId } from '../lib/drafts.js'
import { localDate } from '../lib/format.js'
import { RECURRENCE_CN } from '../lib/parse.js'
import DateInput from './DateInput.jsx'
import { PromptModal } from './Modal.jsx'

// Today, date browsing and the command palette share one correction flow.
export default function ActionEditor({ item, today = localDate(), onClose, onSaved, smaller = false, focus = false, timing = false, nextWeek = null }) {
  const [title, setTitle] = useState(item.title)
  const [minutes, setMinutes] = useState(String(smaller && !item.reserve_date ? Math.min(item.minutes || 15, 15) : item.minutes ?? 0))
  const [date, setDate] = useState(() => {
    if (!nextWeek) return !item.id && item.date < today ? today : item.date || today
    if (item.id && item.date >= nextWeek.start && item.date <= nextWeek.end) return item.date
    const day = nextWeek.days.find(d => nextWeek.limit == null || nextWeek.limit - d.used >= Number(minutes))
    return day?.date || nextWeek.start
  })
  const booked = nextWeek?.days.find(day => day.date === date)
  const used = booked ? booked.used - (item.id && item.date === date ? item.minutes : 0) : 0
  const left = nextWeek?.limit == null ? null : Math.max(0, nextWeek.limit - used)
  const [request, setRequest] = useState(newId)
  const editing = !!item.id
  const movable = !item.reserve_date && !timing && (!editing || item.status === 'open')
  const change = (setter, value) => {
    setter(value)
    if (!editing) setRequest(newId())
  }

  const save = async () => {
    if (!title.trim()) throw new Error('请填写待办名称。')
    const body = { title: title.trim(), minutes: Number(minutes) }
    if (nextWeek) {
      body.next_week = nextWeek.start
      if (!editing && item.goal_id) body.goal_id = item.goal_id
    }
    if (movable && date !== item.date) body.date = date
    const saved = editing
      ? await api.put('/api/actions/' + item.id, { ...body, version: item.version })
      : await api.post('/api/actions', { ...body, date, recurrence: item.recurrence || null, request_id: request })
    onSaved(saved)
  }

  return <PromptModal open title={nextWeek ? '安排下周一步' : smaller ? '调整这一步' : editing ? '编辑待办' : '新建待办'}
    confirm={nextWeek ? (editing ? '确认改到下周' : '确认加入下周') : smaller ? '保存调整' : editing ? '保存修改' : '确认添加'} onSubmit={save} onClose={onClose}>
    <label className="field">{smaller ? '下一步' : '待办名称'}
      <input required maxLength={256} value={title} onChange={e => change(setTitle, e.target.value)} />
    </label>
    {movable && <label className="field">安排日期
      <DateInput required min={nextWeek?.start || (editing && item.date && item.date < today ? item.date : today)}
        max={nextWeek?.end} value={date}
        onChange={e => change(setDate, e.target.value)} />
    </label>}
    <label className="field">预计分钟数
      <input required type="number" min="0" max="240" disabled={!!item.reserve_date} value={minutes} onChange={e => change(setMinutes, e.target.value)} />
    </label>
    {nextWeek && <div className="panel-soft week-booking" aria-live="polite">
      <small>{editing ? '原定 ' + item.date + '，沿用同一条待办。'
        : item.goal_id ? '新建待办，关联「' + item.goal_title + '」。' : '新建独立待办。'}这次操作不增加周草案的确认数。</small>
      {booked && <strong className={left !== null && left < Number(minutes) ? 'adjust-alert' : ''}>
        {date} · 其他安排 {used} 分钟
        {left !== null ? '，可用 ' + left + ' 分钟' : '，未设日预算'}
      </strong>}
    </div>}
    {item.reserve_date && <small className="resume-note">{item.reserve_date} 已预留 {item.reserve_minutes} 分钟。
      如需改期或修改时长，请先在今日页确认进展，或在「调整记录」撤销分段安排。</small>}
    <small className="muted">填 0 表示不限时。{editing && '原计划仍会保留在回顾中。'}
      {item.recurrence && '按「' + RECURRENCE_CN[item.recurrence] + '」重复，下一次从完成时的安排日期推算。'}
      {timing && '计时期间不能改期。'}
      {focus && date !== today && '改期后请重新选择今日重点，本周成果会保留。'}
      {item.session_only && '这是一次推进，做完后仍可继续安排所属任务。'}
    </small>
  </PromptModal>
}
