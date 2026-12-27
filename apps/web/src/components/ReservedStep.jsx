import React, { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { PromptModal } from './Modal.jsx'

export default function ReservedStep({ item, onClose, onSaved }) {
  const [finish, setFinish] = useState(false)
  const [minutes, setMinutes] = useState('')
  const [note, setNote] = useState('')
  async function save() {
    const path = '/api/actions/' + item.id
    if (finish) {
      await api.post(path + '/complete', { finish_all: true, version: item.version })
      onSaved('已完成整条待办，释放了 ' + item.reserve_minutes + ' 分钟的预留。')
    } else {
      const next = await api.post(path + '/continue-reserved', {
        version: item.version, minutes: minutes ? Number(minutes) : null, note: note.trim() || null,
      })
      onSaved(<>已保留 {next.date} 的 {item.reserve_minutes} 分钟。 <Link to={'/agenda?action=' + item.id}>查看安排</Link></>)
    }
  }
  return <PromptModal open title="这次完成了多少？" description={item.title} onSubmit={save} onClose={onClose}
    confirm={finish ? '完成整条待办' : '保留明天的安排'}>
    <label className="check"><input name="done" type="radio" checked={!finish} onChange={() => setFinish(false)} />
      只完成今天的部分，明天继续 {item.reserve_minutes} 分钟
    </label>
    <label className="check"><input name="done" type="radio" checked={finish} onChange={() => setFinish(true)} />
      整条已完成，释放明天的预留时间
    </label>
    {!finish && <>
      <label className="field">今天实际用时（分钟）
        <input type="number" min="1" max="1440" required={!!note.trim()} value={minutes}
          placeholder="可选，留空不计用时" onChange={e => setMinutes(e.target.value)} />
      </label>
      <label className="field">下次从哪里继续？
        <input maxLength={256} value={note} placeholder="随本段用时保存在本机" onChange={e => setNote(e.target.value)} />
      </label>
      <small className="muted">待办保持未完成。填写续做提示时，请同时填写这次的实际用时。</small>
    </>}
  </PromptModal>
}
