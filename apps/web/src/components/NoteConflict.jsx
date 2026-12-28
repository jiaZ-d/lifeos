import React from 'react'
import { formatDateTime } from '../lib/format.js'
import { Overlay } from './Modal.jsx'
import VersionDiff from './VersionDiff.jsx'

function fields(note) {
  return [note.title, note.folder_id, note.goal_id ?? null, note.content_md]
}

export function sameNote(note, draft) {
  const input = fields(draft)
  return fields(note).every((value, i) => value === input[i])
}

export default function NoteConflict({ saved, draft, folders, goals, close, resume }) {
  const goal = id => id ? (goals?.find(item => item.id === id)?.title || '目标') + ' #' + id : '未关联'
  const book = id => {
    const item = folders.find(row => row.id === id)
    return (item ? item.domain + ' / ' + item.name : '笔记本') + ' #' + id
  }
  const labels = ['标题', '笔记本', '关联目标', '正文']
  const display = [null, book, goal, null]
  const input = fields(draft)
  const changes = fields(saved).flatMap((value, i) => {
    if (value === input[i]) return []
    const format = display[i] || (text => text || '（空）')
    return [[labels[i], format(value), format(input[i])]]
  })
  return <Overlay onClose={close} labelledBy="note-conflict-title" width={600}>
    <h2 id="note-conflict-title" className="modal-title">核对笔记版本</h2>
    <p className="muted">最近保存于 {formatDateTime(saved.updated_at)}。{changes.length
      ? '下方只列出不同的字段。' : '两份内容一致。'}</p>
    <VersionDiff changes={changes} />
    <p className="modal-body">继续编辑会保留当前输入。再次点「保存笔记」才会更新原笔记。</p>
    <div className="modal-actions">
      <button type="button" className="ghost" onClick={close}>返回草稿</button>
      <button type="button" onClick={resume}>继续编辑原笔记</button>
    </div>
  </Overlay>
}
