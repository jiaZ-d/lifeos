import React, { useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../api.js'
import { PromptModal } from './Modal.jsx'
import WorkHistory from './WorkHistory.jsx'

export default function ActualTime({ action, onSaved, disabled }) {
  const [minutes, setMinutes] = useState(null)
  if (action.recorded_minutes) return <WorkHistory action={action} completed onSaved={onSaved} disabled={disabled} />
  const recorded = action.actual_minutes != null
  const close = () => setMinutes(null)
  const save = async () => {
    await api.put('/api/actions/' + action.id + '/actual', { minutes: minutes === '' ? null : Number(minutes) })
    close()
    await onSaved()
  }
  return <>
    <button type="button" className="text-button actual-time" disabled={disabled}
      title={'记录实际用时 · ' + action.title} onClick={() => setMinutes(String(action.actual_minutes ?? ''))}>
      {recorded ? '实际 ' + action.actual_minutes + ' 分钟' : '记用时'}
    </button>
    {minutes !== null && createPortal(
      <PromptModal open title="记录实际用时" description={action.title} onClose={close}
        confirm={recorded && minutes === '' ? '清除记录' : '保存用时'} onSubmit={save}>
        <label className="field">实际用时（分钟）
          <input type="number" min="1" max="1440" step="1" required={!recorded}
            value={minutes} onChange={e => setMinutes(e.target.value)} />
        </label>
        <small className="muted">
          {action.original_minutes > 0 && '首次预计 ' + action.original_minutes + ' 分钟。'}
          {recorded ? '留空可清除用时。' : '填写 1 到 1440 的整数。'}撤销完成时会保留已记录的用时。
        </small>
      </PromptModal>, document.body)}
  </>
}
