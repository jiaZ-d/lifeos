import React, { useEffect, useId, useRef, useState } from 'react'
import { api } from '../api.js'
import { otherNoteRefs } from '../lib/noteDraft.js'
import { formatDateTime } from '../lib/format.js'
import { DialogFrame } from './Modal.jsx'
import './CollectionDelete.css'

function watched(tabs, scope) {
  const notes = new Set()
  const folders = new Set()
  if (Number.isInteger(scope)) folders.add(scope)
  for (const tab of tabs) {
    const id = tab.note?.id ?? tab.noteId
    if (id) notes.add(id)
    if (tab.draft?.folder_id) folders.add(tab.draft.folder_id)
  }
  return { note_ids: [...notes], folder_ids: [...folders] }
}

function affected(tabs, preview) {
  const notes = new Set(preview.affected_notes)
  const folders = new Set(preview.affected_folders)
  return tabs.filter(tab => notes.has(tab.note?.id ?? tab.noteId) || folders.has(tab.draft?.folder_id))
}

function difference(before, after) {
  if (!before || before.revision === after.revision) return null
  const changes = []
  for (const [field, unit] of [['folder_count', '个笔记本'], ['note_count', '篇笔记']]) {
    const count = after[field] - before[field]
    if (count) changes.push(`${count > 0 ? '多' : '少'}了 ${Math.abs(count)} ${unit}`)
  }
  return changes.length ? `与上次核对相比，${changes.join('，')}。` : '数量未变，目录或笔记已有更新。'
}

function NoteRows({ rows, previous }) {
  return <ul>{rows.map(note => {
    const older = previous?.recent.find(row => row.id === note.id)
    return <li key={note.id}>
      <span>{note.folder && <small className="muted">{note.folder} / </small>}{note.title}
        {older && older.updated_at !== note.updated_at && <strong>已更新</strong>}
      </span>
      <time dateTime={note.updated_at}>{formatDateTime(note.updated_at)}</time>
    </li>
  })}</ul>
}

export default function CollectionDelete({ target, tabs, storageKey, scope, isDirty, viewDraft, close, refresh, remove }) {
  const titleId = useId()
  const { resource, item, domainId } = target
  const domain = resource === 'domains'
  const kind = domain ? '领域' : '笔记本'
  const path = `/api/knowledge/${resource}/${item.id}`
  const beginReview = () => {
    const others = otherNoteRefs(storageKey)
    return { others, openTabs: watched([...tabs, ...others], scope) }
  }
  const [{ others, openTabs }, setReview] = useState(beginReview)
  const [preview, setPreview] = useState(null)
  const [issue, setIssue] = useState(null)
  const [pending, setPending] = useState(false)
  const [previous, setPrevious] = useState(null)
  const [{ page, members }, setView] = useState({ page: 0, members: 'notes' })
  const books = members === 'folders'
  const [list, setList] = useState(null)
  const cancel = useRef(null)
  const related = preview ? affected(tabs, preview) : []
  const drafts = related.filter(isDirty)
  const otherCount = preview ? affected(others, preview).length : 0
  const change = preview && difference(previous, preview)

  useEffect(() => {
    const request = new AbortController()
    api.post(path + '/delete-preview', openTabs, { signal: request.signal }).then(data => {
      if (request.signal.aborted) return
      // Do not authorize a replacement with the same row ID, even before the dialog opened.
      if (!item.created_at || item.created_at !== data.created_at || item.name !== data.name ||
          domainId !== data.domain_id || data.id !== item.id) {
        setIssue({ text: `原${kind}已移动、改名或被替换。请从更新后的目录重新选择。`, changed: true })
      } else if (!/^[a-f0-9]{64}$/.test(data.revision)) {
        setIssue({ text: '无法确认目录版本，请刷新页面后重试。' })
      } else setPreview(data)
    }).catch(error => {
      if (request.signal.aborted) return
      setIssue(error.status === 404 ? { text: '原目录已不存在。', changed: true }
        : { text: '读取删除范围失败，请检查连接后重试。' })
    })
    return () => request.abort()
  }, [path, openTabs, item, domainId, kind])

  useEffect(() => {
    if (!page || !preview) return
    const request = new AbortController()
    api.post(path + '/delete-preview', { page, members }, { signal: request.signal, preview: preview.revision })
      .then(data => {
        if (!request.signal.aborted) setList(data)
      })
      .catch(error => {
        if (request.signal.aborted) return
        setPrevious(preview)
        setPreview(null)
        setView({ page: 0, members: 'notes' })
        setIssue(error.status === 404 ? { text: '原目录已不存在。', changed: true }
          : { text: error.status === 409 ? error.message : '无法读取清单，请重新核对。', check: true })
        cancel.current?.focus()
      })
    return () => request.abort()
  }, [page, members, path, preview])

  function turn(next, type = members) {
    setList(null)
    setView({ page: next, members: type })
    cancel.current?.focus()
  }

  function dismiss() {
    if (pending) return
    close()
    if (issue?.changed || issue?.check || previous) refresh()
  }

  async function submit() {
    if (page || pending || !preview || drafts.length) return
    // A different tab may have started editing after the preview was opened.
    // Only compare links at the point of deletion, never on each keystroke.
    if (JSON.stringify(others) !== JSON.stringify(otherNoteRefs(storageKey))) {
      setPrevious(preview)
      setPreview(null)
      setIssue({ text: '其他窗口的草稿已变化，未删除任何内容。请重新核对。', check: true })
      cancel.current?.focus()
      return
    }
    setPending(true)
    try {
      await remove(path, preview, related)
    } catch (error) {
      // A response can be lost after commit. Never repeat the DELETE on a retry.
      setPrevious(preview)
      setPreview(null)
      setIssue(error.status === 404 ? { text: '原目录已不存在，请返回目录核对。', changed: true }
        : { text: error.status === 409 ? error.message : '未收到删除确认，请先重新核对目录。', check: true })
      cancel.current?.focus()
    } finally {
      setPending(false)
    }
  }

  return <DialogFrame width={476} onClose={dismiss} labelledBy={titleId}>
    <h2 id={titleId} className="modal-title">{page ? (books ? '将删除的笔记本' : '将删除的笔记') : `删除${kind}？`}</h2>
    <section key={page} className="kb-delete-body" aria-label="删除范围">
      {!preview && !issue && <p role="status" className="muted">正在核对目录和笔记…</p>}
      {issue && <p role="alert" className="notice error">{issue.text}</p>}
      {page > 0 && (list ? <div className="kb-delete-recent">
        <h3>{preview.name} · 共 {books ? `${preview.folder_count} 个笔记本` : `${preview.note_count} 篇`}</h3>
        {books ? <ul>{list.members.map(book => <li key={book.id}>
          <span>{book.name}</span><small className="muted">{book.note_count} 篇</small>
        </li>)}</ul> : <NoteRows rows={list.members} previous={previous} />}
      </div> : <p role="status" className="muted">正在核对第 {page} 页…</p>)}
      {preview && !page && <>
        {change && <p className="kb-delete-drafts" role="status">{change}</p>}
        <div className="kb-delete-scope">
          {!domain && <p className="muted">{preview.domain}</p>}
          <strong>{preview.name}</strong>
          <p>{domain && <>{preview.folder_count} 个笔记本 · </>}{preview.note_count} 篇笔记</p>
        </div>
        {domain && preview.folders.length > 0 && <p className="muted kb-delete-books">
          包含{preview.folders.map(name => `「${name}」`).join('、')}
          {preview.folder_count > preview.folders.length && <>等笔记本
            <button type="button" className="text-button" disabled={pending}
              onClick={() => turn(1, 'folders')}>查看全部 {preview.folder_count} 个笔记本</button>
          </>}
        </p>}
        {preview.recent.length > 0 && <div className="kb-delete-recent">
          <div className="kb-delete-heading">
            <h3>最近更新</h3>
            {preview.note_count > 3 && <button type="button" className="text-button" disabled={pending}
              onClick={() => turn(1, 'notes')}>查看全部 {preview.note_count} 篇</button>}
          </div>
          <NoteRows rows={preview.recent} previous={previous} />
        </div>}
        {otherCount > 0 && <p className="kb-delete-drafts" role="status">
          其他窗口有 {otherCount} 篇相关草稿。删除后本机草稿会保留，可能需要重新选择笔记本或另存。
        </p>}
        {drafts.length > 0
          ? <p className="kb-delete-drafts" role="status">当前窗口有 {drafts.length} 篇相关草稿，请先保存、移走或放弃修改。</p>
          : <p className="modal-body">此操作无法撤销。{preview.note_count > 0 && '其中的笔记将被永久删除。'}</p>}
      </>}
    </section>
    {page > 0 && list && list.pages > 1 && <div className="kb-delete-pages">
      <button type="button" className="ghost" disabled={page <= 1} onClick={() => turn(page - 1)}>上一页</button>
      <span className="muted" role="status">{page} / {list.pages}</span>
      <button type="button" className="ghost" disabled={page >= list.pages} onClick={() => turn(page + 1)}>下一页</button>
    </div>}
    <div className="modal-actions">
      <button type="button" className="ghost" onClick={dismiss} ref={cancel} aria-disabled={pending}>
        {issue?.changed ? '返回目录' : '取消'}
      </button>
      {issue && !issue.changed && <button type="button" onClick={() => {
        cancel.current?.focus()
        setIssue(null)
        setReview(beginReview())
      }}>重新核对</button>}
      {page > 0 ? <button type="button" onClick={() => turn(0)}>返回概览</button>
        : drafts.length > 0 ? <button type="button" onClick={() => viewDraft(drafts[0].key)}>查看草稿</button>
        : preview && <button type="button" className="danger" onClick={submit} disabled={pending}>
          {pending ? '正在删除…' : otherCount ? '保留草稿并删除目录' : '永久删除'}
        </button>}
    </div>
  </DialogFrame>
}
