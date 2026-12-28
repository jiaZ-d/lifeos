import React, { useLayoutEffect, useState } from 'react'
import { useOutletContext } from 'react-router-dom'
import LocalInbox from './LocalInbox.jsx'
import { stage } from '../lib/inbox.js'
import { api } from '../api.js'
import { draftKey, newId, readDraft, writeDraft } from '../lib/drafts.js'
import { CATEGORIES, CATEGORY_CN, MINUTES_OPTIONS } from '../lib/format.js'
import { parseQuickInput, parseRecord, RECURRENCE_CN } from '../lib/parse.js'
import { Segmented } from './Segmented.jsx'
import { GoalField } from './GoalLinks.jsx'
import DraftShelf from './DraftShelf.jsx'
import DateInput from './DateInput.jsx'

const quickPreview = data => typeof data?.text === 'string' && data.text.trim()
const empty = { text: '', goal_id: null, date: '', repeat: '', minutes: '', category: '', literal: false }

export default function QuickCapture({ today, goals, busy, run, reload, tools }) {
  const account = useOutletContext()
  const key = draftKey(account, 'quick')
  const [inboxError, setInboxError] = useState('')
  const [draft, setDraft] = useState(() => {
    const saved = readDraft(key, null)
    return quickPreview(saved) ? saved : { ...empty, requestId: newId(), mode: 'action' }
  })
  const [saved, setSaved] = useState(true)
  const change = patch => setDraft(current => ({ ...current, ...patch, requestId: newId() }))
  useLayoutEffect(() => {
    setSaved(writeDraft(key, draft.text.trim() ? draft : null))
  }, [key, draft])

  const inbox = draft.mode === 'inbox'
  const record = draft.mode === 'entry'
  const parsed = draft.literal ? { title: draft.text.trim() } : parseQuickInput(draft.text, new Date(today + 'T12:00:00'))
  const entry = parseRecord(draft.text)
  const category = draft.category || entry.category
  const timed = ['work', 'exercise', 'study'].includes(category)
  const minutes = draft.minutes !== '' ? Number(draft.minutes) : (parsed.minutes ?? 0)
  const date = draft.date || parsed.date || today
  const repeat = draft.repeat || parsed.recurrence || 'none'
  const blocked = !record && (minutes > 240 || date < today || !parsed.title)
  const missingGoal = goals && draft.goal_id && !goals.some(g => g.id === draft.goal_id)

  function submit(e) {
    e.preventDefault()
    if (busy || !draft.text.trim()) return
    if (inbox) {
      if (!stage(account, draft.text)) {
        setInboxError('本机暂存失败，请先复制保留。')
        return
      }
      setInboxError('')
      setDraft({ ...empty, requestId: newId(), mode: 'inbox' })
      return
    }
    if (blocked || missingGoal) return
    run(async () => {
      let message
      if (record) {
        const extra = timed && entry.minutes > 0 && entry.minutes <= 1440 ? { minutes: entry.minutes } : {}
        await api.post('/api/entries', {
          categories: [category], content: entry.content, goal_id: draft.goal_id, extra_json: extra,
          request_id: draft.requestId, ai_allowed: false, is_private: false,
        })
        message = '已保存到「记录 · ' + CATEGORY_CN[category] + '」。'
      } else {
        await api.post('/api/actions', {
          request_id: draft.requestId,
          title: parsed.title, minutes, date, goal_id: draft.goal_id, recurrence: repeat === 'none' ? null : repeat,
        })
        if (date !== today) message = '已添加到 ' + date + ' 的待办。'
        else if (repeat !== 'none') message = '已添加，完成后会自动生成下一次。'
      }
      setDraft({ ...empty, requestId: newId(), mode: 'action' })
      return message
    })
  }

  return <><form className="quick-capture" onSubmit={submit}>
    {!busy && !draft.text.trim() && <DraftShelf storageKey={key} preview={quickPreview} />}
    <div className="capture-heading">
      <Segmented label="快速添加" options={[['action', '待办'], ['entry', '随手记'], ['inbox', '收件箱']]} value={draft.mode}
        onChange={mode => change({ mode })} disabled={busy} />
      {tools}
    </div>
    <fieldset disabled={busy}>
      {inbox ? <>
        <div className="capture-line">
          <input aria-label="收件箱内容" placeholder="先记下来，稍后再整理" maxLength={256} value={draft.text}
            onChange={e => change({ text: e.target.value })} />
          <button disabled={busy || !draft.text.trim()}>暂存本机</button>
        </div>
        {inboxError && <small role="alert">{inboxError}</small>}
      </> : <>
      <div className="capture-line">
        <input aria-label={record ? '随手记内容' : '待办名称'} maxLength={256} value={draft.text}
          placeholder={record ? '例如，慢跑 3 公里半小时' : '例如，下周三读书半小时'}
          onChange={e => change({ text: e.target.value })} />
        <button disabled={busy || !draft.text.trim() || blocked || !!missingGoal}>{record ? '保存记录' : '添加待办'}</button>
      </div>
      {(record || draft.text.trim() || draft.goal_id || draft.date) && <div className="capture-options">
        {record ? <label>分类
          <select aria-label="随手记分类" value={draft.category} onChange={e => change({ category: e.target.value })}>
            <option value="">自动 · {CATEGORY_CN[category]}</option>
            {CATEGORIES.map(([id, label]) => <option value={id} key={id}>{label}</option>)}
          </select>
        </label> : <>
          <DateInput aria-label="待办日期" min={today} value={date} onChange={e => change({ date: e.target.value })} />
          <select aria-label="预计用时" value={draft.minutes} onChange={e => change({ minutes: e.target.value })}>
            <option value="">{parsed.minutes ? '识别为 ' + parsed.minutes + ' 分钟' : '识别用时'}</option>
            <option value="0">不限时</option>
            {MINUTES_OPTIONS.map(m => <option key={m} value={m}>{m} 分钟</option>)}
          </select>
          <select aria-label="循环" value={draft.repeat} onChange={e => change({ repeat: e.target.value })}>
            <option value="">{RECURRENCE_CN[parsed.recurrence] || '自动识别循环'}</option>
            <option value="none">不重复</option>
            {Object.entries(RECURRENCE_CN).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
        </>}
        <GoalField goals={goals} value={draft.goal_id} onChange={goal_id => change({ goal_id })} />
      </div>}
      {record && <small className="muted">保存为今日非私密记录，默认不供 AI 使用。
        {timed && entry.minutes > 0 && entry.minutes <= 1440 && '同时记录用时 ' + entry.minutes + ' 分钟。'}
      </small>}
      {!record && draft.text.trim() && <div className="capture-preview">
        <span aria-live="polite">{!parsed.title ? '请补充待办名称' : minutes > 240 ? '单次最长 240 分钟，请修改时长'
          : [parsed.title, date === today ? '今天' : date, minutes ? minutes + ' 分钟' : '不限时', RECURRENCE_CN[repeat]].filter(Boolean).join(' · ')}</span>
        <button type="button" className="text-button" onClick={() => change({ literal: !draft.literal })}>
          {draft.literal ? '恢复识别' : '保留原文'}</button>
      </div>}
      {date < today && !record && <small role="alert">日期已过，请重新选择。</small>}
      {missingGoal && <small role="alert">原目标已不可用，请重新选择或取消关联。</small>}
      </>}
      {!saved && <small role="alert">本机草稿写入失败，请及时保存。</small>}
    </fieldset>
  </form>
    <LocalInbox goals={goals} active={inbox} reload={reload} />
  </>
}
