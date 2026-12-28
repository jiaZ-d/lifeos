import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import { CATEGORY_CN, formatDateTime } from '../lib/format.js'
import { CATEGORY_FIELDS } from '../lib/recordDraft.js'
import { Overlay } from './Modal.jsx'
import VersionDiff from './VersionDiff.jsx'

const valueOf = value => value == null || value === '' ? '未填写'
  : typeof value === 'object' ? JSON.stringify(value) : String(value)

function differences(saved, draft, goals) {
  const rows = []
  const add = (label, left, right) => {
    if (left !== right) rows.push([label, left, right])
  }
  const names = row => row.categories.map(c => CATEGORY_CN[c] || c).join('、')
  const goal = id => id ? (goals?.find(g => g.id === id)?.title || '目标 ' + id) : '未关联'
  const tags = row => row.tags?.map(t => '「' + t + '」').join(' ') || '无'
  add('分类', names(saved), names(draft))
  add('标题', valueOf(saved.title), valueOf(draft.title))
  add('内容', valueOf(saved.content), valueOf(draft.content))
  add('心情', valueOf(saved.mood), valueOf(draft.mood))
  if (saved.goal_id !== draft.goal_id) {
    const left = goal(saved.goal_id), right = goal(draft.goal_id)
    rows.push(['关联目标', left === right ? left + ' #' + saved.goal_id : left,
      left === right ? right + ' #' + draft.goal_id : right])
  }
  add('标签', tags(saved), tags(draft))
  add('允许 AI 使用', saved.ai_allowed ? '是' : '否', draft.ai_allowed ? '是' : '否')
  const fields = CATEGORY_FIELDS[saved.primary_category]
  const keys = new Set([...Object.keys(saved.extra_json || {}), ...Object.keys(draft.extra_json || {})])
  for (const k of keys) add(fields?.[k]?.[0] || k, valueOf(saved.extra_json?.[k]), valueOf(draft.extra_json?.[k]))
  return rows
}

// Only read the conflicting public row on demand. Neither opening this view
// nor choosing to continue editing writes to the server.
export default function RecordConflict({ entryId, createdAt, draft, goals, hasFile, close, resume, fork }) {
  const [saved, setSaved] = useState(null)
  const [error, setError] = useState('')
  const [missing, setMissing] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    api.get('/api/entries?entry_id=' + entryId, { signal: controller.signal }).then(([row]) => {
      if (controller.signal.aborted) return
      if (!row || (createdAt && row.created_at !== createdAt)) {
        setMissing(true)
        setError('原记录已删除。可以把当前输入转为新草稿。')
      } else if (row.id !== entryId || row.is_private || !row.updated_at) {
        setError('无法读取这条记录的公开版本。请返回草稿，核对列表。')
      } else setSaved(row)
    }).catch(err => { if (!controller.signal.aborted) setError(err.message) })
    return () => controller.abort()
  }, [entryId, createdAt])

  const changes = saved ? differences(saved, draft, goals) : []
  const sameCategories = saved && saved.categories.join() === draft.categories.join()
  return <Overlay onClose={close} labelledBy="record-conflict-title" width={560}>
    <h2 id="record-conflict-title" className="modal-title">核对记录版本</h2>
    {error ? <p role="alert">{error}</p> : !saved ? <p role="status">正在读取已保存版本…</p> : <>
      <p className="muted">最近保存于 {formatDateTime(saved.updated_at)}。{changes.length
        ? '这里只列出不同的字段。' : '两份表单的内容一致。'}</p>
      <VersionDiff changes={changes} />
      <p className="modal-body">{sameCategories ? <>
        继续编辑会保留当前输入。点「保存修改」后才会更新原记录。{hasFile && '所选附件会在正文保存后上传。'}
      </> : '分类不同，不能覆盖原记录。转为新草稿后可单独保存。'}</p>
    </>}
    <div className="modal-actions">
      <button type="button" className="ghost" onClick={close}>返回草稿</button>
      {(missing || changes.length > 0) && <button type="button" className={sameCategories ? 'ghost' : ''}
        onClick={fork}>转为新草稿</button>}
      {sameCategories && <button type="button" onClick={() => resume(saved)}>继续编辑原记录</button>}
    </div>
  </Overlay>
}
