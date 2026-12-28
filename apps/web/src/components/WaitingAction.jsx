import React, { useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../api.js'
import { localDate } from '../lib/format.js'
import DateInput from './DateInput.jsx'
import { PromptModal } from './Modal.jsx'

export default function WaitingAction({ item, today = localDate(), disabled, onSaved, resume = false }) {
  const [open, setOpen] = useState(false)
  const editing = item.status === 'waiting'
  const text = resume ? (editing ? '恢复安排' : '改期') : editing ? '修改等待' : '等待'
  return <>
    <button type="button" className="text-button" aria-label={text + ' · ' + item.title}
      disabled={disabled} onClick={() => setOpen(true)}>{text}</button>
    {open && <WaitingDialog {...{ item, today, onSaved, resume }} close={() => setOpen(false)} />}
  </>
}

export function WaitingDialog({ item, today, onSaved, resume = false, close }) {
  const [date, setDate] = useState(resume ? today : item.check_on && item.check_on >= today ? item.check_on : '')
  const [reason, setReason] = useState(item.wait_reason || '')
  async function submit() {
    const op = resume ? 'resume' : 'wait'
    await api.post('/api/actions/' + item.id + '/' + op, { version: item.version,
      ...(resume ? { date } : { check_on: date || null, reason: reason.trim() || null }) })
    close()
    onSaved(resume ? '已安排在 ' + date + '。' : '已移到「待办安排 → 等待中」。')
  }
  return createPortal(<PromptModal open title={resume ? '重新安排' : '等待中'} description={item.title}
      confirm={resume ? '确认安排' : '保存等待'} onSubmit={submit} onClose={close}>
      {item.reserve_date && <small className="resume-note">转入等待会释放两天的安排，保留合计 {item.minutes + item.reserve_minutes} 分钟的估时。</small>}
      {!resume && <label className="field">在等什么？
        <input maxLength={256} placeholder="可选，例如等同事确认数据" value={reason} onChange={e => setReason(e.target.value)} />
      </label>}
      <label className="field">{resume ? '安排日期' : '下次查看日期（可选）'}
        <DateInput required={resume} min={today} value={date} onChange={e => setDate(e.target.value)} />
      </label>
      <small className="muted">{resume ? '将回到可执行的待办列表，保留原估与已投入的时间。'
        : '等待期间不移到次日，不占预算，不自动补排。到查看日会在今日页提醒，留空可随时从「等待中」找回。'}</small>
    </PromptModal>, document.body)
}
