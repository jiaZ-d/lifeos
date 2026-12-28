import React, { lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import './Knowledge.css'
import { GoalField, GoalLink, useGoalOptions } from '../components/GoalLinks.jsx'
import DraftShelf from '../components/DraftShelf.jsx'
import { isNoteDraft, notePreview, otherNoteRefs } from '../lib/noteDraft.js'
import NoteConflict, { sameNote } from '../components/NoteConflict.jsx'
import { draftKey, newId, readDraft, writeDraft } from '../lib/drafts.js'
import { useBlocker, useLoaderData, useOutletContext, useSearchParams } from 'react-router-dom'
import { Markdown, prepareMarkdown } from '../components/Markdown.jsx'
import MoreRows from '../components/MoreRows.jsx'
import { Page } from '../components/Page.jsx'
import { Icon } from '../components/Icon.jsx'
import { Segmented } from '../components/Segmented.jsx'
import { Disclosure } from '../components/Disclosure.jsx'
import { ConfirmModal, deferredDialog, MenuItem, MoreMenu, PromptModal } from '../components/Modal.jsx'
import { EmptyState, Notice } from '../components/Feedback.jsx'
import { api } from '../api.js'
import { useNotePages } from '../lib/useNotePages.js'
import { useNoteSearch } from '../lib/useNoteSearch.js'
import { prepareEditorRuntime } from '../lib/editorRuntime.js'

const ROOT = '/api/knowledge'
const destinationOf = folder => ({ folder_id: folder.id, folder_created_at: folder.created_at })
const MODES = [['edit', '编辑'], ['split', '分屏'], ['preview', '预览']]
const UPDATED = new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric' })
const tabTitle = (tab) => tab.draft?.title.trim() || tab.note?.title || tab.title || '新笔记'

function KnowledgeArticle({ content }) {
  return content.trim() ? <Markdown content={content} className="kb-article" />
    : <p className="kb-article muted">这篇笔记还没有正文。</p>
}

function TextEditor({ content, onChange }) {
  return <>
    <p role="status">完整编辑器暂不可用，仍可编辑和保存 Markdown 原文。</p>
    <textarea aria-label="笔记正文" rows={16} value={content} onChange={event => onChange(event.target.value)} />
  </>
}

const CollectionDelete = deferredDialog(() => import('../components/CollectionDelete.jsx'))
const loadEditor = () => import('../components/KnowledgeEditor.jsx').catch(() => ({ default: TextEditor }))
const KnowledgeEditor = lazy(loadEditor)
const editorIntent = { onPointerEnter: loadEditor, onFocus: loadEditor }

function prepareEditor() {
  loadEditor()
  prepareEditorRuntime()
}

function hasChanges(tab, content = tab?.draft?.content_md ?? '') {
  if (!tab?.draft) return false
  // baseline：编辑器初始化时对「已保存内容」做 Markdown 规范化后的回读值。
  // 直接拿存储原文比较会把规范化差异误判成修改（打开编辑就弹「放弃修改？」）。
  if ((tab.draft.goal_id ?? null) !== (tab.note?.goal_id ?? null)) return true
  const titleChanged = tab.draft.title !== (tab.note?.title || '')
  const folderChanged = Boolean(tab.note && (tab.draft.folder_id !== tab.note.folder_id ||
    (tab.draft.folder_created_at && tab.note.folder_created_at && tab.draft.folder_created_at !== tab.note.folder_created_at)))
  if (tab.baseline != null) return titleChanged || folderChanged || content !== tab.baseline
  return titleChanged || folderChanged || content.trimEnd() !== (tab.note?.content_md ?? '').trimEnd()
}

// Match SQLite LIKE's ASCII folding without changing Unicode offsets. Treat
// punctuation as text, and keep the original characters in the highlighted span.
const asciiLower = value => value.replace(/[A-Z]/g, ch => ch.toLowerCase())
function highlight(text, needle) {
  if (!needle) return text
  const at = (/[a-z]/.test(needle) ? asciiLower(text) : text).indexOf(needle)
  if (at < 0) return text
  return <>{text.slice(0, at)}<mark>{text.slice(at, at + needle.length)}</mark>{text.slice(at + needle.length)}</>
}

function NoteList({ notes, term, canMove, onOpen, onMove, onDelete }) {
  const needle = asciiLower(term)
  const inSnippet = needle.replace(/\s+/g, ' ')
  return (
    <ul className="kb-note-list">
      {notes.map((note) => (
        <li key={note.id} className="kb-note-row">
          <button type="button" className="kb-note-open" data-note-id={note.id}
            onPointerDown={prepareMarkdown} onFocus={prepareMarkdown}
            onClick={event => onOpen(note, event.currentTarget)}>
            <span className="kb-note-copy">
              <strong>{highlight(note.title, needle)}</strong>
              {note.snippet && <span className="kb-snippet">{highlight(note.snippet, inSnippet)}</span>}
              <span className="muted">{note.domain} / {note.folder}</span>
            </span>
          </button>
          <div className="kb-note-tools">
            <time dateTime={note.updated_at}>{UPDATED.format(new Date(note.updated_at))}</time>
            <MoreMenu label={`「${note.title}」的更多操作`}>
              <MenuItem disabled={!canMove} aria-describedby={canMove ? undefined : 'kb-move-unavailable'}
                onClick={() => onMove(note)}>移动笔记</MenuItem>
              <MenuItem danger onClick={() => onDelete(note)}>删除笔记</MenuItem>
            </MoreMenu>
          </div>
        </li>
      ))}
    </ul>
  )
}

function NoteTabs({ tabs, activeKey, disabled, isDirty, onSelect, onClose }) {
  const elements = useRef({})
  const keys = ['list', ...tabs.map((tab) => tab.key)]
  const selected = activeKey ?? 'list'

  useLayoutEffect(() => {
    const element = elements.current[selected]
    element?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    if (document.activeElement === document.body) element?.focus({ preventScroll: true })
  }, [selected])

  const selectByKey = (event, key) => {
    const index = keys.indexOf(key)
    const next = { Home: 0, End: keys.length - 1,
      ArrowLeft: (index - 1 + keys.length) % keys.length, ArrowRight: (index + 1) % keys.length }[event.key]
    if (next === undefined || disabled) return
    event.preventDefault()
    onSelect(keys[next] === 'list' ? null : keys[next])
    elements.current[keys[next]]?.focus()
  }

  return <div className="kb-tabs" role="tablist" aria-label="已打开的笔记">
    {keys.map((key, index) => {
      const tab = tabs[index - 1]
      const title = tab ? tabTitle(tab) : '笔记列表'
      return <div key={key} role="presentation" className="kb-tab-item" data-selected={selected === key}>
        <button type="button" role="tab" id={`kb-tab-${key}`} ref={(element) => { elements.current[key] = element }}
          className="kb-tab" title={title} aria-selected={selected === key} aria-controls="kb-tab-content"
          disabled={disabled} tabIndex={selected === key ? 0 : -1}
          onClick={() => onSelect(tab?.key ?? null)} onKeyDown={(event) => selectByKey(event, key)}>
          <span>{title}</span>
          {tab && isDirty?.(tab) && <span className="kb-tab-dirty" aria-label="有未保存的修改" title="有未保存的修改" />}
        </button>
        {tab && <button type="button" className="kb-tab-close" aria-label={`关闭页签「${title}」`}
          title="关闭页签" disabled={disabled} onClick={() => onClose(key)}><Icon name="close" size={14} /></button>}
      </div>
    })}
  </div>
}

// 领域/笔记本行的「···」。菜单排在行下方（不悬停浮层），避免被可滚动的目录面板裁掉。
function CollectionActions({ id, name, open, disabled, onToggle, onClose, children }) {
  const trigger = useRef(null)
  return (
    <div className="kb-domain-menu-anchor"
      onBlur={(event) => {
        if (open && !event.currentTarget.contains(event.relatedTarget)) onClose()
      }}
      onKeyDown={(event) => {
        if (event.key === 'Escape' && open) {
          event.stopPropagation()
          onClose()
          trigger.current?.focus()
        }
      }}>
      <button ref={trigger} type="button" className="kb-domain-icon" disabled={disabled}
        aria-label={`「${name}」的更多操作`} title="更多操作"
        aria-expanded={open} aria-controls={open ? id : undefined} onClick={onToggle}>
        <Icon name="dots" size={16} />
      </button>
      {open && <div className="menu kb-domain-menu" id={id}
        role="group" aria-label={`「${name}」的管理操作`} onClick={onClose}>{children}</div>}
    </div>
  )
}

export default function Knowledge() {
  const [params] = useSearchParams()
  const linkedNote = Number(params.get('note')) || null
  const openedNote = useRef(null)
  const listPosition = useRef(null)
  const initialLibrary = useLoaderData()?.library
  const [library, setLibrary] = useState(null)
  const tree = library?.domains
  const notes = library?.notes ?? []
  const loadingLibrary = useRef(null)
  const [selection, setScope] = useState('recent')
  const scope = selection.id ?? selection
  const [query, setQuery] = useState('')
  const [composing, setComposing] = useState(false)
  const [everywhere, setEverywhere] = useState(false)
  const [titleOnly, setTitleOnly] = useState(false)
  const storageKey = draftKey(useOutletContext(), 'knowledge')
  const [draftSaved, setDraftSaved] = useState(true)
  const [workspace, setWorkspace] = useState(() => {
    const saved = readDraft(storageKey, null)
    const tabs = Array.isArray(saved?.tabs) ? saved.tabs.filter(isNoteDraft).map(tab => ({
      ...tab, requestId: /^[a-f0-9]{32}$/.test(tab.requestId) ? tab.requestId : newId(),
      // An older local draft knows only a row number. Require one explicit
      // destination choice before it can write to a possibly reused ID.
      draft: { ...tab.draft, folder_created_at: tab.draft.folder_created_at || null },
    })) : []
    return { tabs, activeKey: tabs.find(t => t.key === saved?.activeKey)?.key ?? tabs[0]?.key ?? null }
  })
  const { tabs, activeKey } = workspace
  const activeTab = tabs.find((tab) => tab.key === activeKey)
  const { note = null, draft = null, mode = 'edit' } = activeTab || {}
  const goals = useGoalOptions(Boolean(draft || note?.goal_id))
  // dialog：{ kind: 'confirm' | 'prompt', … }，统一走全站的弹窗组件
  const [dialog, setDialog] = useState(null)
  const [message, setMessage] = useState(null) // { text, error? }
  const [saving, setSaving] = useState(false)
  const [removing, setRemoving] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [collectionsOpen, setCollectionsOpen] = useState(false)
  const [collapsedDomains, setCollapsedDomains] = useState({})
  const [collectionActions, setCollectionActions] = useState(null)
  const tabSequence = useRef(Math.max(0, ...tabs.map(tab => Number(tab.key.split('-')[1]))))
  const editorValue = useRef(null)

  const folders = useMemo(() => (tree || []).flatMap(domain =>
    domain.folders.map(folder => ({ ...folder, domain: domain.name }))), [tree])
  const selectedFolder = folders.find(folder => folder.id === scope && folder.created_at === selection.created_at)
  const destination = draft ?? note
  const location = folders.find(folder => folder.id === destination?.folder_id &&
    (!destination.folder_created_at || folder.created_at === destination.folder_created_at))
  const unverifiedFolder = draft?.folder_created_at === null
  const missingFolder = unverifiedFolder || Boolean(draft && tree && !location)
  const term = query.trim()
  const searching = Boolean(term)
  const page = useNotePages(library, selectedFolder)
  const staleScope = page.stale || (tree && typeof scope === 'number' && !selectedFolder)
  const searchFolder = everywhere ? null : selectedFolder ?? null
  const search = useNoteSearch({
    term, library: staleScope ? null : library, folder: searchFolder, titleOnly, composing, keepForReturn: Boolean(listPosition.current?.query),
  })
  const results = searching ? search.notes
    : scope === 'recent' ? notes.slice(0, 5) : page.notes

  const busy = saving || uploading || removing
  const liveContent = () => editorValue.current?.() ?? draft?.content_md ?? ''
  // 活动页签的脏检查统一走编辑器实时回读值（与基线比较），圆点/状态文字/离开拦截共用
  const dirty = activeTab?.key === activeKey && activeTab?.draft
    ? hasChanges(activeTab, liveContent())
    : hasChanges(activeTab)
  const tabIsDirty = (tab) => tab?.key === activeKey ? hasChanges(tab, liveContent()) : hasChanges(tab)
  const captureActive = (items, content) => items.map((tab) => tab.key === activeKey && tab.draft
    ? { ...tab, draft: { ...tab.draft, content_md: content } }
    : tab)

  const persist = items => {
    const changed = items.filter(tab => hasChanges(tab))
    return writeDraft(storageKey, changed.length ? { tabs: changed, activeKey } : null)
  }

  // Vditor debounces its input callback. A route change may unmount it before
  // the callback fires, without dispatching pagehide. Read the live Markdown
  // while the editor is still attached, only at a transition boundary.
  const flushDraft = () => {
    const content = liveContent()
    const latest = draft && content !== draft.content_md ? captureActive(tabs, content) : tabs
    if (latest === tabs && draftSaved) return true
    return persist(latest) || !latest.some(tab => hasChanges(tab))
  }
  const blocker = useBlocker(({ nextLocation }) => {
    const stored = flushDraft()
    return nextLocation.pathname !== '/login' && (busy || !stored)
  })

  useLayoutEffect(() => {
    setDraftSaved(persist(tabs))
  }, [storageKey, tabs, activeKey])

  const updateTab = (key, update) => setWorkspace((current) => ({
    ...current, tabs: current.tabs.map((tab) => tab.key === key ? update(tab) : tab),
  }))
  const setDraft = (value) => updateTab(activeKey, (tab) => ({
    ...tab, draft: typeof value === 'function' ? value(tab.draft) : value,
  }))
  const setMode = (value) => updateTab(activeKey, (tab) => ({ ...tab, mode: value }))

  const fail = (error) => setMessage({ text: error.message || String(error), error: true })
  const load = async (initial) => {
    loadingLibrary.current?.abort()
    const request = new AbortController()
    loadingLibrary.current = request
    try {
      const data = await (initial || api.get(`${ROOT}/library`, { signal: request.signal }))
      if (request.signal.aborted) return
      setLibrary(data)
      return data
    } catch (error) {
      if (!request.signal.aborted) throw error
    }
  }
  useLayoutEffect(() => {
    load(initialLibrary).catch(fail)
    return () => loadingLibrary.current?.abort()
  }, [initialLibrary])

  useEffect(() => {
    if (!tabs.some((tab) => tab.draft)) return undefined
    const beforeUnload = event => {
      if (flushDraft() && !busy) return
      event.preventDefault()
      event.returnValue = ''
    }
    const onVisibility = () => {
      if (document.visibilityState === 'hidden' && !flushDraft()) setDraftSaved(false)
    }
    window.addEventListener('pagehide', flushDraft)
    window.addEventListener('beforeunload', beforeUnload)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      window.removeEventListener('pagehide', flushDraft)
      window.removeEventListener('beforeunload', beforeUnload)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [tabs, activeKey, busy, draftSaved, storageKey])

  useEffect(() => {
    if (blocker.state !== 'blocked') return
    if (busy) {
      blocker.reset()
      return
    }
    setDraftSaved(false)
    setDialog({
      kind: 'confirm',
      title: '放弃未保存的修改？',
      description: '浏览器未能保存最新草稿。离开知识库会丢失尚未写入的修改。',
      confirm: '放弃并离开', danger: true,
      action: blocker.proceed,
      cancel: blocker.reset,
    })
  }, [blocker, busy])

  const activateTab = (key, addedTab, replaceKey) => {
    if (busy) return
    if (key && searching) setQuery('')
    if (key === activeKey) return
    const content = liveContent()
    setWorkspace((current) => {
      const captured = captureActive(current.tabs, content)
      const next = replaceKey ? captured.map(tab => tab.key === replaceKey ? addedTab : tab)
        : addedTab ? [...captured, addedTab] : captured
      return { activeKey: key, tabs: next }
    })
    setMessage(null)
  }

  const removeTabs = (keys) => {
    const content = liveContent()
    setWorkspace((current) => {
      const remaining = captureActive(current.tabs, content).filter((tab) => !keys.includes(tab.key))
      if (!keys.includes(current.activeKey)) return { ...current, tabs: remaining }
      const index = current.tabs.findIndex((tab) => tab.key === current.activeKey)
      return { tabs: remaining, activeKey: remaining[Math.min(index, remaining.length - 1)]?.key ?? null }
    })
  }

  const closeTab = (key) => {
    if (busy) return
    const tab = tabs.find((item) => item.key === key)
    if (tabIsDirty(tab)) {
      setDialog({
        kind: 'confirm',
        title: '关闭未保存的笔记？', description: `「${tabTitle(tab)}」的未保存修改将被丢弃。`,
        confirm: '放弃并关闭', danger: true, action: () => removeTabs([key]),
      })
    } else removeTabs([key])
  }

  const clearQuery = () => {
    setQuery('')
    setTitleOnly(false)
    setEverywhere(false)
    setComposing(false)
  }

  const changeQuery = value => {
    // Entering search replaces the editor in this page. Keep the latest
    // value in the tab as well as in its browser draft.
    if (!searching && draft && value.trim()) {
      const content = liveContent()
      if (content !== draft.content_md) setDraft(current => ({ ...current, content_md: content }))
    }
    setQuery(value)
  }

  const resetScope = (value) => {
    listPosition.current = null
    activateTab(null)
    clearQuery()
    setScope(value)
    setCollectionsOpen(false)
    setCollectionActions(null)
  }
  const chooseScope = (value) => { if (!busy) resetScope(value) }

  const fetchNote = async (key, id, version) => {
    updateTab(key, (tab) => ({ ...tab, loading: true, error: null }))
    try {
      const expected = version ? '?expected_updated_at=' + encodeURIComponent(version) : ''
      const loaded = await api.get(`${ROOT}/notes/${id}${expected}`)
      updateTab(key, (tab) => ({ ...tab, note: loaded, loading: false }))
    } catch (error) {
      updateTab(key, (tab) => ({
        ...tab, loading: false, stale: error.status === 412,
        error: error.status === 404 ? '关联的笔记不存在。' : error.message,
      }))
    }
  }

  // 编辑器就绪：只在第一次进入编辑时记录规范化基线；切页签/模式不重置，
  // 否则带着未保存修改回来会被误判成「没有修改」。
  const handleEditorReady = (value) => updateTab(activeKey, (tab) => {
    if (tab.baseline != null || !tab.draft) return tab
    // A restored draft can already contain local edits. Normalizing that input
    // must never mark it as the saved document and remove the last local copy.
    const saved = tab.note?.content_md ?? ''
    if (tab.draft.content_md !== saved) return { ...tab, baseline: saved }
    // Use the same normalized value for the live editor and local persistence.
    // Otherwise the editor's trailing newline can create a phantom draft.
    return { ...tab, baseline: value, draft: { ...tab.draft, content_md: value } }
  })

  const openNote = (item, button) => {
    if (busy) return
    if (button) {
      listPosition.current = { id: item.id, top: button.getBoundingClientRect().top, query, scope }
    }
    prepareMarkdown()
    const existing = tabs.find((tab) => tab.note?.id === item.id || tab.noteId === item.id)
    if (existing) {
      const changed = item.updated_at && item.updated_at !== (existing.note?.updated_at ?? existing.version)
      if (!changed || existing.draft) {
        activateTab(existing.key)
        if (changed) setMessage({ text: '原笔记版本已变化，已保留正在编辑的草稿。保存时会再次核对。' })
        return
      }
    }
    // A fresh result can supersede a read-only tab. Replace it in place with
    // a new key so an older, slower response cannot populate the new reader.
    const key = `note-${++tabSequence.current}`
    activateTab(key, {
      key, noteId: item.id, folderId: item.folder_id, version: item.updated_at, title: item.title, loading: true,
    }, existing?.key)
    fetchNote(key, item.id, item.updated_at)
  }

  useEffect(() => {
    if (!tree || !linkedNote || busy || openedNote.current === linkedNote) return
    openedNote.current = linkedNote
    openNote(notes.find(n => n.id === linkedNote) || { id: linkedNote, title: '正在打开…' })
  }, [tree, linkedNote, busy])

  const startEdit = () => {
    prepareEditor()
    setMode('edit')
    updateTab(activeKey, (tab) => ({
      ...tab, baseline: null, conflicted: false, conflictId: null, deleted: false,
      draft: { title: note.title, content_md: note.content_md, folder_id: note.folder_id,
        folder_created_at: note.folder_created_at ?? location?.created_at, goal_id: note.goal_id },
    }))
    setMessage(null)
  }

  const createDomain = () => setDialog({
    kind: 'prompt', title: '新建领域', input: '领域名称',
    action: async (name) => {
      await api.post(`${ROOT}/domains`, { name })
      await load()
      setCollectionsOpen(true)
    },
  })

  const renameDomain = (domain) => setDialog({
    kind: 'prompt', title: '重命名领域', input: '领域名称', initialValue: domain.name, confirm: '保存名称',
    action: async (name) => {
      await api.put(`${ROOT}/domains/${domain.id}`, { name, expected_domain_created_at: domain.created_at })
      await load()
      setMessage({ text: `领域已重命名为「${name}」。` })
    },
  })

  const moveFolder = (folder, sourceDomainId) => setDialog({
    kind: 'prompt',
    title: '移动笔记本',
    description: `「${folder.name}」中的笔记会一起移动。`,
    selectLabel: '目标领域',
    options: tree.filter((domain) => domain.id !== sourceDomainId)
      .map((domain) => ({ id: domain.id, label: domain.name })),
    confirm: '移动',
    action: async (target) => {
      await api.put(`${ROOT}/folders/${folder.id}`, {
        domain_id: Number(target), expected_source_id: sourceDomainId,
        expected_domain_created_at: tree.find(d => d.id === Number(target))?.created_at,
        expected_folder_created_at: folder.created_at,
      })
      await load()
      setMessage({ text: '笔记本及其中的笔记已移动。' })
    },
  })

  const moveNote = (item) => {
    const sourceId = item.folder_id ?? notes.find((entry) => entry.id === item.id)?.folder_id
    const targets = folders.filter((folder) => folder.id !== sourceId)
    if (!targets.length) return
    setDialog({
      kind: 'prompt',
      title: '移动笔记',
      description: `为「${item.title}」选择目标。可以选择其他领域下的笔记本。`,
      selectLabel: '目标笔记本',
      options: targets.map((folder) => ({ id: folder.id, label: `${folder.domain} / ${folder.name}` })),
      confirm: '移动',
      action: async (target) => {
        const destination = destinationOf(targets.find(f => f.id === Number(target)))
        const opened = tabs.find(tab => tab.note?.id === item.id)
        const result = await api.put(`${ROOT}/notes/${item.id}`, {
          folder_id: destination.folder_id, expected_folder_created_at: destination.folder_created_at,
          expected_updated_at: opened?.note.updated_at ?? item.updated_at,
        })
        setWorkspace((current) => ({
          ...current,
          tabs: current.tabs.map((tab) => tab.note?.id === item.id ? {
            ...tab, note: { ...tab.note, ...destination, updated_at: result.updated_at },
            draft: tab.draft?.folder_id === sourceId ? { ...tab.draft, ...destination } : tab.draft,
          } : tab),
        }))
        await load()
        setMessage({ text: '笔记已移动。' })
      },
    })
  }

  const createFolder = (domain) => setDialog({
    kind: 'prompt', title: '新建笔记本', input: '笔记本名称', description: `保存在「${domain.name}」。`,
    action: async (name) => {
      const created = await api.post(`${ROOT}/domains/${domain.id}/folders`, {
        name, expected_domain_created_at: domain.created_at,
      })
      await load()
      resetScope(created)
    },
  })

  const createNote = () => {
    if (busy) return
    if (staleScope) {
      setMessage({ text: '原笔记本已变化，请从目录中重新选择。', error: true })
      setCollectionsOpen(true)
      return
    }
    const destination = selectedFolder ?? location ?? folders.find(f => f.id === notes[0]?.folder_id) ?? folders[0]
    if (!destination) {
      if (!tree?.length) createDomain()
      else if (tree.length === 1) createFolder(tree[0])
      else {
        setCollectionsOpen(true)
        setMessage({ text: '请点击目录中对应领域旁的「+」，新建笔记本。' })
      }
      return
    }
    prepareEditor()
    const key = `draft-${++tabSequence.current}`
    activateTab(key, { key, requestId: newId(), mode: 'edit', draft: { title: '', content_md: '', ...destinationOf(destination) } })
  }

  const refreshDirectory = () => load().catch(() => {
    setMessage({ text: '目录刷新失败，请重新读取。', error: true, refresh: true })
  })

  const refreshSelection = async (failedKey) => {
    if (busy) return
    setMessage(null)
    try {
      const fresh = await load()
      if (!fresh) return
      // Keep the retry action until the new directory actually arrives.
      // Never fall back to an unrelated book or drop an open draft.
      if (failedKey) {
        setWorkspace(current => ({
          tabs: current.tabs.filter(tab => tab.key !== failedKey || tab.draft),
          activeKey: current.activeKey === failedKey ? null : current.activeKey,
        }))
      }
      if (typeof scope === 'number' && !fresh.domains.some(domain => domain.folders.some(
        folder => folder.id === scope && folder.created_at === selection.created_at
      ))) setCollectionsOpen(true)
    } catch {
      setMessage({ text: '目录读取失败，请重新刷新。', error: true })
    }
  }

  const removeCollection = async (path, preview, related) => {
    if (busy || related.some(tabIsDirty)) return
    setRemoving(true)
    try {
      await api.del(path, { preview: preview.revision })
      removeTabs(related.map(tab => tab.key))
      if (preview.affected_folders.includes(scope)) {
        listPosition.current = null
        setScope('all')
      }
      setMessage({ text: `已删除「${preview.name}」。` })
      setDialog(null)
      await refreshDirectory()
    } finally { setRemoving(false) }
  }

  const viewDraft = key => {
    setDialog(null)
    setCollectionsOpen(false)
    activateTab(key)
    requestAnimationFrame(() => document.querySelector('.kb-compose-fields input')?.focus())
  }

  const deleteNote = item => {
    if (busy) return
    const affected = tabs.filter(tab => tab.note?.id === item.id || tab.noteId === item.id)
    const unsaved = affected.find(tabIsDirty)
    if (unsaved) {
      setDialog({
        kind: 'confirm', title: '这篇笔记还有草稿',
        description: '请先保存或放弃未保存的修改，再删除笔记。',
        confirm: '查看草稿', action: () => viewDraft(unsaved.key),
      })
      return
    }
    const otherKeys = () => otherNoteRefs(storageKey).filter(tab => tab.noteId === item.id).map(tab => tab.key)
    const others = otherKeys()
    setDialog({
      kind: 'confirm', title: `删除「${item.title}」？`,
      description: others.length
        ? `其他窗口有 ${others.length} 篇相关草稿。删除原文后，本机草稿会保留，需要另存为新笔记。`
        : '这篇笔记将被永久删除。',
      confirm: others.length ? '保留草稿并删除原文' : '删除', danger: true,
      action: async () => {
        if (JSON.stringify(others) !== JSON.stringify(otherKeys())) {
          throw new Error('其他窗口的草稿已变化，未删除笔记。请重新核对。')
        }
        const version = encodeURIComponent(item.updated_at)
        try {
          await api.del(`${ROOT}/notes/${item.id}?expected_updated_at=${version}`)
        } catch (error) {
          if (error.status === 409 || error.status === 404) await load().catch(() => {})
          throw error
        }
        removeTabs(affected.map(tab => tab.key))
        setMessage({ text: '笔记已删除。' })
        await refreshDirectory()
      },
    })
  }

  const actionsFor = (id, name) => ({
    id: `kb-actions-${id}`,
    name,
    disabled: busy,
    open: collectionActions === id,
    onToggle: () => setCollectionActions((current) => current === id ? null : id),
    onClose: () => setCollectionActions((current) => current === id ? null : current),
  })

  const currentInput = () => ({
    title: draft.title.trim(), content_md: liveContent(),
    folder_id: draft.folder_id, goal_id: draft.goal_id ?? null,
  })

  const originalGone = () => {
    updateTab(activeKey, tab => ({ ...tab, conflicted: true, conflictId: null, deleted: true }))
    setMessage({ text: '原笔记已删除，可以将草稿另存为新笔记。', error: true })
  }

  const checkVersion = async () => {
    const id = activeTab.conflictId || note?.id
    if (busy || !id) return
    setSaving(true)
    try {
      const saved = await api.get(`${ROOT}/notes/${id}`)
      const createdAt = note?.created_at ?? activeTab.conflictCreatedAt
      if (createdAt && saved.created_at !== createdAt) return originalGone()
      setDialog({ kind: 'version', saved, input: currentInput() })
    } catch (error) {
      if (error.status === 404) originalGone()
      else fail(error)
    } finally { setSaving(false) }
  }

  const resumeVersion = () => {
    const { saved } = dialog
    updateTab(activeKey, tab => ({
      ...tab, note: saved, noteId: saved.id, baseline: saved.content_md, conflicted: false, conflictId: null,
    }))
    setDialog(null)
    setMessage({ text: '已保留当前输入。核对后点「保存笔记」更新原笔记。' })
  }

  const saveNote = async (copy = false) => {
    if (busy || dialog || missingFolder || !draft?.title.trim()) return
    if (activeTab.conflicted && !copy) {
      if (!activeTab.deleted) await checkVersion()
      return
    }
    setSaving(true)
    setMessage(null)
    const data = currentInput()
    const folderCreated = draft.folder_created_at ?? location?.created_at
    const body = { ...data, expected_folder_created_at: folderCreated }
    const original = copy ? null : note
    const requestId = copy ? newId() : activeTab.requestId
    // Commit to the copy before sending it, so a lost response retries the
    // same submission, including after a reload or transfer to another tab.
    updateTab(activeKey, tab => ({
      ...tab, draft: { ...tab.draft, content_md: data.content_md },
      ...(copy && { requestId, note: null, noteId: null, baseline: null,
        conflicted: false, conflictId: null, deleted: false }),
    }))
    const complete = async (result) => {
      const id = result.id ?? original.id
      updateTab(activeKey, tab => ({
        ...tab, noteId: id, draft: null, baseline: null, conflicted: false, conflictId: null, deleted: false,
        note: { ...original, ...data, id, folder_created_at: folderCreated,
          created_at: result.created_at ?? original?.created_at, updated_at: result.updated_at },
      }))
      setMessage({ text: '笔记已保存。' })
      await load().catch(() => setMessage({ text: '笔记已保存，目录刷新失败。请刷新页面查看。', error: true }))
    }
    try {
      if (original && !original.updated_at) {
        updateTab(activeKey, tab => ({ ...tab, conflicted: true }))
        setMessage({ text: '草稿缺少原笔记版本，请先核对。', error: true })
        return
      }
      const result = original
        ? await api.put(`${ROOT}/notes/${original.id}`, { ...body, expected_updated_at: original.updated_at })
        : await api.post(`${ROOT}/notes`, { ...body, request_id: requestId })
      await complete(result)
    } catch (error) {
      if (error.status === 412) {
        setMessage({ text: error.message, error: true, folder: true })
        await refreshDirectory()
        return
      }
      if (error.status !== 409 && !(original && error.status === 404)) return fail(error)
      const id = original?.id ?? Number(error.headers?.get('X-LifeOS-Note-Id'))
      const createdAt = original?.created_at ?? error.headers?.get('X-LifeOS-Created-At')
      let deleted = !id
      if (original) {
        // A successful PUT whose acknowledgement was lost also looks stale.
        // Only exact content equality permits closing the draft automatically.
        try {
          const saved = await api.get(`${ROOT}/notes/${id}`)
          // Only a version of the same note can acknowledge the old PUT.
          if (createdAt && saved.created_at !== createdAt) deleted = true
          else if (sameNote(saved, data)) return await complete(saved)
          else if (error.status === 404) {
            setMessage({ text: '笔记本或关联目标已删除，请重新选择。', error: true })
            await load().catch(() => {})
            return
          }
        } catch (lookup) {
          if (lookup.status !== 404) return fail(lookup)
          deleted = true
        }
      }
      if (deleted && original) originalGone()
      else {
        updateTab(activeKey, tab => ({ ...tab, conflicted: true, conflictId: id || null, conflictCreatedAt: createdAt, deleted }))
        fail(error)
      }
      await load().catch(() => {})
    } finally {
      setSaving(false)
    }
  }

  // 放弃编辑：有未保存修改时先确认；新笔记直接关页签，已有笔记回到阅读视图。
  const discardDraft = () => {
    const go = () => {
      if (note) {
        setMode('edit')
        updateTab(activeKey, (tab) => ({ ...tab, draft: null, baseline: null }))
        setMessage(null)
      } else removeTabs([activeKey])
    }
    if (dirty) {
      setDialog({
        kind: 'confirm',
        title: '放弃未保存的修改？',
        description: `「${tabTitle(activeTab)}」的未保存修改将被丢弃。`,
        confirm: '放弃修改', danger: true, action: go,
      })
    } else go()
  }

  useEffect(() => {
    if (!draft) return undefined
    const shortcut = (event) => {
      if (!event.isComposing && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
        event.preventDefault()
        saveNote()
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [activeTab, busy, dialog])

  const showingNote = Boolean(activeTab)
  const scopeTitle = selectedFolder?.name || (scope === 'recent' ? '最近更新' : '全部笔记')
  const searchPending = searching && search.pending && !search.notes.length
  const noteReady = showingNote && !searching && !activeTab?.loading && !activeTab?.error

  useLayoutEffect(() => {
    const saved = listPosition.current
    if (!saved || activeKey) return
    if (saved.scope !== scope) { listPosition.current = null; return }
    if (!saved.restoring && saved.query) {
      saved.restoring = true
      setQuery(saved.query)
      return
    }
    if (searchPending || (!searching && page.pending)) return
    listPosition.current = null
    const row = document.querySelector(`.kb-note-open[data-note-id="${saved.id}"]`)
    if (!row) return
    // Restore the selected row even after the tab bar changes the layout.
    row.focus({ preventScroll: true })
    window.scrollBy(0, row.getBoundingClientRect().top - saved.top)
  }, [activeKey, scope, searchPending, searching, page.pending, query])

  // 目录加载失败时只留提示条，不再在下面显示「还没有笔记」的空状态。
  const listBranch = staleScope ? (
    <div className="empty-state" role="alert">
      <p>原笔记本已删除或被替换，请{selectedFolder ? '刷新目录后' : '从目录中'}重新选择。</p>
      <button type="button" className="ghost" onClick={() => refreshSelection()}>刷新目录</button>
    </div>
  ) : tree || !message?.error ? (
    <>
      {searching && <div className="kb-filters">
        {selectedFolder && <Segmented label="笔记搜索范围"
          options={[[false, '当前笔记本'], [true, '全部笔记']]} value={everywhere} onChange={setEverywhere} />}
        <label><input type="checkbox" checked={titleOnly}
          onChange={event => setTitleOnly(event.target.checked)} />仅搜标题</label>
      </div>}
      <div className="kb-list-heading">
        {selectedFolder && !searching && <p className="muted">{selectedFolder.domain}</p>}
        <h2>{searching ? '搜索结果' : scopeTitle}</h2>
        {searching && <p className="muted" role="status">
          {searchFolder && <>{searchFolder.domain} / {searchFolder.name}</>}
          {results.length > 0 && <>{searchFolder && ' · '}{search.next ? '已显示' : '共'} {results.length} 篇</>}
        </p>}
      </div>
      {!tree && <div className="empty-state muted" role="status">正在加载知识库…</div>}
      {!searching && page.pending && !results.length && <p role="status">正在加载笔记…</p>}
      {searchPending && <div className="empty-state muted" role="status">正在搜索…</div>}
      {results.length > 0 && <>
        {folders.length < 2 && <p className="muted kb-move-hint" id="kb-move-unavailable">
          需要另一个已有的笔记本才能移动笔记。
        </p>}
        <NoteList key={searching ? 'search' : scope} notes={results} term={term} canMove={folders.length > 1}
          onOpen={openNote} onMove={moveNote} onDelete={deleteNote} />
      </>}
      {!searching && scope !== 'recent' && page.has_more && (!page.pending || results.length > 0) &&
        <MoreRows cursor={`${scope}:${results.at(-1)?.id}`} pending={page.pending} error={page.error} onLoad={page.more}>
          加载更多笔记（{results.length} / {selectedFolder?.count ?? library?.total}）
        </MoreRows>}
      {searching && (search.next || search.error) &&
        <MoreRows key={term} cursor={search.next?.before_id} pending={search.pending}
          error={search.error} onLoad={search.more}>加载更多匹配笔记</MoreRows>}
      {tree && !searchPending && !(searching ? search?.error : page.pending || page.error) && results.length === 0 && (
        <EmptyState
          title={searching ? '没有匹配的笔记' : '这里还没有笔记'}
          action={searching ? (
            titleOnly ? <button type="button" className="ghost" onClick={() => setTitleOnly(false)}>同时搜索正文</button>
              : searchFolder && <button type="button" className="ghost" onClick={() => setEverywhere(true)}>在全部笔记中查找</button>
          ) : <button type="button" className="ghost" onClick={createNote}>
            {!tree.length ? '新建领域' : folders.length ? '写笔记'
              : tree.length === 1 ? '新建笔记本' : '选择领域'}
          </button>}>
          {searching ? (titleOnly || searchFolder ? '试试扩大搜索范围或缩短关键词。' : '试试缩短关键词。') : !tree.length
            ? '先创建领域和笔记本，再写第一篇。' : folders.length ? '新建一篇笔记，记录值得留存的内容。'
              : '先在目录里的领域下新建一个笔记本。'}
        </EmptyState>
      )}
      {!searching && scope === 'recent' && library?.total > 5 && (
        <div className="kb-recent-more">
          <button type="button" className="text-button" onClick={() => chooseScope('all')}>
            查看全部 {library.total} 篇笔记 →
          </button>
        </div>
      )}
    </>
  ) : null

  // 确认类弹窗关闭后再执行动作；失败原因显示在页头下方的提示条里。
  const runDialogAction = async (current) => {
    try {
      await current.action?.()
    } catch (error) {
      fail(error)
    }
  }

  return (
    <div className="kb-page">
      <Page title="知识库" desc="按领域和笔记本整理 Markdown 笔记，支持全文搜索。" actions={<>
        <button type="button" className="ghost kb-collections-toggle" aria-expanded={collectionsOpen}
          aria-controls="kb-collections" onClick={() => setCollectionsOpen(!collectionsOpen)}>
          <Icon name={collectionsOpen ? 'close' : 'records'} />{collectionsOpen ? '收起目录' : '目录'}
        </button>
        <button type="button" {...editorIntent} onClick={createNote} disabled={!tree || busy}>
          <Icon name="plus" />新建笔记
        </button>
      </>}>

      <Notice notice={message}>
        {(!tree || message?.refresh) && message?.error && <button type="button" className="ghost retry-button"
          onClick={() => { setMessage(null); load().catch(fail) }}>重试</button>}
      </Notice>

      {!tabs.length && !busy && <DraftShelf storageKey={storageKey} preview={notePreview} />}
      <div className="kb-workspace">
        <aside className={`kb-collections ${collectionsOpen ? 'is-open' : ''}`} id="kb-collections" aria-label="笔记目录">
          <div className="kb-quick-links">
            <button type="button" aria-current={scope === 'recent' && !searching ? 'page' : undefined}
              onClick={() => chooseScope('recent')}>最近更新</button>
            <button type="button" aria-current={scope === 'all' && !searching ? 'page' : undefined}
              onClick={() => chooseScope('all')}>全部笔记 <span>{library?.total ?? 0}</span></button>
          </div>
          <div className="kb-collections-head">
            <h2>领域与笔记本</h2>
            <button type="button" className="text-button" disabled={busy} onClick={createDomain}>新建领域</button>
          </div>
          {tree?.map((domain) => {
            const foldersOpen = !collapsedDomains[domain.id]
            const foldersId = `kb-folders-${domain.id}`
            return (
              <div key={domain.id} className="kb-domain">
                <div className="kb-domain-header">
                  <Disclosure className="kb-domain-toggle" open={foldersOpen} aria-controls={foldersId}
                    title={domain.name}
                    onToggle={() => setCollapsedDomains((current) => ({ ...current, [domain.id]: foldersOpen }))}>
                    <strong>{domain.name}</strong>
                  </Disclosure>
                  <button type="button" className="kb-domain-icon" disabled={busy}
                    aria-label={`在「${domain.name}」下新建笔记本`} title="新建笔记本"
                    onClick={() => createFolder(domain)}><Icon name="plus" size={16} /></button>
                  <CollectionActions {...actionsFor(`domain-${domain.id}`, domain.name)}>
                    <MenuItem onClick={() => renameDomain(domain)}>重命名</MenuItem>
                    <MenuItem danger onClick={() => setDialog({
                      kind: 'collection', resource: 'domains', item: domain, domainId: domain.id,
                    })}>删除领域</MenuItem>
                  </CollectionActions>
                </div>
                <ul id={foldersId} hidden={!foldersOpen}>
                  {domain.folders.map((folder) => (
                    <li key={folder.id} className="kb-folder-row">
                      <button type="button" className="kb-folder-link" aria-current={selectedFolder?.id === folder.id && !searching ? 'page' : undefined}
                        title={folder.name} onClick={() => chooseScope(folder)}>
                        <span>{folder.name}</span><span className="kb-folder-count">{folder.count}</span>
                      </button>
                      <CollectionActions {...actionsFor(`folder-${folder.id}`, folder.name)}>
                        <MenuItem disabled={tree.length < 2}
                          title={tree.length < 2 ? '请先创建另一个领域' : undefined}
                          onClick={() => moveFolder(folder, domain.id)}>移动笔记本</MenuItem>
                        <MenuItem danger onClick={() => setDialog({
                          kind: 'collection', resource: 'folders', item: folder, domainId: domain.id,
                        })}>删除笔记本</MenuItem>
                      </CollectionActions>
                    </li>
                  ))}
                </ul>
              </div>
            )
          })}
        </aside>

        <section className="kb-surface" aria-label={searching ? '搜索结果' : showingNote ? '笔记' : '笔记列表'}
          aria-busy={showingNote && !searching ? activeTab?.loading : undefined}>
          {tabs.length > 0 && <NoteTabs tabs={tabs} activeKey={activeKey} isDirty={tabIsDirty}
            disabled={busy} onSelect={activateTab} onClose={closeTab} />}
          <div id="kb-tab-content" role={tabs.length ? 'tabpanel' : undefined}
            aria-labelledby={tabs.length ? `kb-tab-${activeKey ?? 'list'}` : undefined}>
            <div className="kb-toolbar">
              <input type="search" aria-label="搜索笔记" maxLength={120} value={query} enterKeyHint="search"
                onKeyDown={event => {
                  if (event.key === 'Enter' && !event.repeat && !event.nativeEvent.isComposing &&
                      event.nativeEvent.keyCode !== 229) search.submit()
                }}
                placeholder={searchFolder ? '在当前笔记本中搜索' : '搜索笔记标题或正文'}
                onCompositionStart={() => setComposing(true)}
                onCompositionEnd={event => { setComposing(false); changeQuery(event.currentTarget.value) }}
                onChange={event => (event.target.value || composing) ? changeQuery(event.target.value) : clearQuery()} />
              {searching && <button type="button" className="text-button" onClick={clearQuery}>清空</button>}
              {noteReady && !draft && <button type="button" className="ghost" {...editorIntent} onClick={startEdit}>
                <Icon name="edit" />编辑笔记
              </button>}
            </div>
            {noteReady ? (
              draft ? (
                <div className="kb-compose">
                  <div className="kb-compose-fields">
                    <input aria-label="笔记标题" placeholder="笔记标题" autoFocus value={draft.title} maxLength={256}
                      onChange={(event) => setDraft({ ...draft, title: event.target.value })} disabled={saving} />
                    <GoalField goals={goals} value={draft.goal_id} disabled={busy}
                      onChange={goal_id => setDraft(current => ({ ...current, goal_id }))} />
                    <label>笔记本
                      <select value={missingFolder ? '' : draft.folder_id} disabled={busy}
                        onChange={(event) => {
                          const chosen = folders.find(f => f.id === Number(event.target.value))
                          if (chosen) {
                            setDraft({ ...draft, ...destinationOf(chosen) })
                            if (message?.folder) setMessage(null)
                          }
                        }}>
                        {missingFolder && <option value="" disabled>
                          {unverifiedFolder ? '旧草稿，请确认笔记本' : '原笔记本已删除，请重新选择'}
                        </option>}
                        {folders.map((folder) => <option key={folder.id} value={folder.id}>{folder.domain} / {folder.name}</option>)}
                      </select>
                    </label>
                  </div>
                  <div className="kb-compose-toolbar">
                    <Segmented label="编辑模式" options={MODES} value={mode} disabled={busy}
                      onChange={(value) => {
                        setDraft((current) => ({ ...current, content_md: liveContent() }))
                        setMode(value)
                      }} />
                    <div className="row">
                      <span className="muted" role="status">{uploading ? '正在上传图片…'
                        : saving ? '正在保存…' : dirty ? (draftSaved ? '草稿已保存在本机浏览器' : '草稿写入失败，请及时保存') : ''}</span>
                      <button type="button" className="text-button" disabled={busy} onClick={discardDraft}>放弃修改</button>
                      {activeTab.conflicted ? <>
                        {!activeTab.deleted && <button type="button" className="ghost" disabled={busy}
                          onClick={checkVersion}>核对版本</button>}
                        <button type="button" disabled={busy || missingFolder || !draft.title.trim()}
                          onClick={() => saveNote(true)}>另存为新笔记</button>
                      </> : <button type="button" disabled={busy || missingFolder || !draft.title.trim()}
                        onClick={() => saveNote()}>保存笔记</button>}
                    </div>
                  </div>
                  <div inert={saving ? '' : undefined}>
                    {mode === 'preview' ? <KnowledgeArticle content={draft.content_md} /> : (
                      <Suspense key={activeKey + mode} fallback={<p role="status">正在打开编辑器…</p>}>
                        <KnowledgeEditor fallback={TextEditor} content={draft.content_md} mode={mode} readValue={editorValue}
                          onReady={handleEditorReady}
                          onUpload={setUploading} onError={fail}
                          onChange={(content) => setDraft((current) => current && ({ ...current, content_md: content }))} />
                      </Suspense>
                    )}
                  </div>
                </div>
              ) : (
                <>
                  <header className="kb-document-heading">
                    <p className="muted">{location ? `${location.domain} / ${location.name}` : ''}</p>
                    <h2>{note.title}</h2>
                    <GoalLink goals={goals} id={note.goal_id} />
                    <p className="muted">更新于 <time dateTime={note.updated_at}>{UPDATED.format(new Date(note.updated_at))}</time></p>
                  </header>
                  <KnowledgeArticle content={note.content_md} />
                </>
              )
            ) : showingNote && !searching ? (
              activeTab?.loading ? <div className="empty-state muted" role="status">正在打开笔记…</div>
                : activeTab?.error ? <div className="empty-state" role="alert">
                  {activeTab.error}
                  <div className="row">
                    {activeTab.stale
                      ? <button type="button" className="ghost" onClick={() => refreshSelection(activeKey)}>刷新列表</button>
                      : <button type="button" className="ghost" onClick={() => fetchNote(activeKey, activeTab.noteId, activeTab.version)}>重试</button>}
                  </div>
                </div> : null
            ) : listBranch}
          </div>
        </section>
      </div>

      {dialog?.kind === 'collection' && <CollectionDelete target={dialog}
        storageKey={storageKey} tabs={tabs} scope={scope}
        isDirty={tabIsDirty} viewDraft={viewDraft} refresh={refreshDirectory} remove={removeCollection}
        close={() => setDialog(null)} />}
      {dialog?.kind === 'version' && <NoteConflict saved={dialog.saved} draft={dialog.input}
        folders={folders} goals={goals} close={() => setDialog(null)} resume={resumeVersion} />}
      {dialog?.kind === 'confirm' && (
        <ConfirmModal open title={dialog.title} body={dialog.description} confirm={dialog.confirm} danger={dialog.danger}
          onConfirm={() => { const current = dialog; setDialog(null); runDialogAction(current) }}
          onCancel={() => { dialog.cancel?.(); setDialog(null) }} />
      )}
      {dialog?.kind === 'prompt' && (
        <PromptModal open title={dialog.title} description={dialog.description} label={dialog.input}
          selectLabel={dialog.selectLabel} options={dialog.options} initial={dialog.initialValue ?? ''}
          confirm={dialog.confirm} danger={dialog.danger}
          onSubmit={async (value) => {
            try {
              await dialog.action(value)
              setDialog((current) => current === dialog ? null : current)
            } catch (error) {
              if (error.status === 412 || error.status === 404) refreshDirectory()
              throw error
            }
          }}
          onClose={() => { dialog.cancel?.(); setDialog(null) }} />
      )}
      </Page>
    </div>
  )
}
