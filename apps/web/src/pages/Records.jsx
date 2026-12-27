import React, { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useBlocker, useOutletContext, useSearchParams } from 'react-router-dom'
import { GoalField, GoalLink, useGoalOptions } from '../components/GoalLinks.jsx'
import DraftShelf from '../components/DraftShelf.jsx'
import { draftKey, newId, readDraft, writeDraft } from '../lib/drafts.js'
import { api, getToken } from '../api.js'
import MoreRows from '../components/MoreRows.jsx'
import { useEntryPages } from '../lib/useEntryPages.js'
import { Page } from '../components/Page.jsx'
import { ConfirmModal, PromptModal } from '../components/Modal.jsx'
import { Icon } from '../components/Icon.jsx'
import { Segmented } from '../components/Segmented.jsx'
import { Check, Field } from '../components/Field.jsx'
import { EmptyState, Notice } from '../components/Feedback.jsx'
import { CATEGORIES, CATEGORY_CN, CATEGORY_FIELDS, formatDateTime } from '../lib/format.js'

const EXTRA_TEMPLATES = {
  work: { minutes: '' },
  routine: { sleep_hours: '' },
  diet: { meal: '', health: '' },
  study: { minutes: '', subject: '' },
  exercise: { type: '', minutes: '', intensity: '' },
  social: { occasion: '' },
}
const MOOD_LABEL = { 1: '很低落', 2: '有点低', 3: '一般', 4: '不错', 5: '很好' }
const EMPTY_FORM = { title: '', content: '', mood: 3, tags: '' }

// 附件存的文件名带 uuid 前缀，展示原始名称
function attachmentName(rel) {
  const base = rel.split('/').pop()
  return /^[0-9a-f]{32}_/.test(base) ? base.slice(33) : base
}

// Draft writes stay synchronous. Keystrokes and progress notices do not change
// the rows, so they should not rebuild an entire search result.
const EntryList = React.memo(function EntryList({ list, fromSearch, unlocked, goals, actions }) {
  return list.map((e) => {
    const decrypted = e.is_private && (fromSearch ? e : unlocked[e.id])
    return (
      <div className="entry-item" key={e.id}>
        <div className="entry-copy">
          <div className="head">
            {e.categories.map((c) => <span key={c} className={`badge cat cat-${c}`}>{CATEGORY_CN[c] || c}</span>)}
            {e.is_private && <span className="badge warn"><Icon name="lock" size={12} />私密</span>}
            {!e.is_private && e.goal_id && <GoalLink goals={goals} id={e.goal_id} />}
            {!e.ai_allowed && <span className="badge">AI 不可用</span>}
            <b>{e.is_private && !decrypted ? '私密记录' : ((decrypted?.title ?? e.title) || '(无标题)')}</b>
          </div>
          {e.is_private && !decrypted ? (
            <div className="content muted">内容已加密。解锁后可查看标题、正文和附件。</div>
          ) : (
            <>
              <div className="content">{decrypted ? decrypted.content : e.content}</div>
              {(decrypted ? decrypted.tags : e.tags)?.length > 0 && (
                <div className="row">{(decrypted?.tags || e.tags).map((t) => <span className="badge" key={t}>{t}</span>)}</div>
              )}
            </>
          )}
          {(!e.is_private || decrypted) && (e.attachments || []).length > 0 && (
            <div className="attach-chips">
              {e.attachments.map((rel, index) => (
                <button type="button" key={rel} className="attach-chip"
                  onClick={() => actions.current.download(e, index)}>
                  <Icon name="download" />{attachmentName(rel)}
                </button>
              ))}
            </div>
          )}
        </div>
        <div className="entry-side">
          <time dateTime={e.created_at}>{formatDateTime(e.created_at)}</time>
          <div className="ops">
            {e.is_private && !decrypted
              ? <button type="button" className="text-button" onClick={() => actions.current.setUnlocking(e)}>解锁查看</button>
              : <button type="button" className="icon-button" aria-label="编辑这条记录" title="编辑" onClick={() => actions.current.startEdit(decrypted || e)}>
                  <Icon name="edit" />
                </button>}
            <button type="button" className="icon-button destructive" aria-label="删除这条记录" title="删除"
              onClick={() => actions.current.setConfirmDelete(e)}><Icon name="trash" /></button>
          </div>
        </div>
      </div>
    )
  })
})

export default function Records() {
  const account = useOutletContext()
  const goals = useGoalOptions()
  const [params, setParams] = useSearchParams()
  const linkedId = Number(params.get('entry')) || null
  const key = draftKey(account, 'records')
  const [restored] = useState(() => {
    const saved = readDraft(key, null)
    return saved && EXTRA_TEMPLATES[saved.cat] && saved.form && !saved.editing?.is_private ? saved : null
  })
  const [requestId, setRequestId] = useState(() => restored?.requestId || newId())
  const [pendingId, setPendingId] = useState(restored?.pendingId || null)
  const [cat, setCat] = useState(restored?.cat || 'work')
  const page = useEntryPages(cat, linkedId)
  const entriesLoading = page.pending && !page.next
  const [form, setForm] = useState(restored?.form || EMPTY_FORM)
  const [extra, setExtra] = useState(restored?.extra || { ...EXTRA_TEMPLATES.work })
  const [isPrivate, setIsPrivate] = useState(false)
  const [pin, setPin] = useState('')
  const [aiAllowed, setAiAllowed] = useState(restored?.aiAllowed ?? false)
  const [msg, setMsg] = useState(null) // { text, error? }
  const [busy, setBusy] = useState(false)
  const [file, setFile] = useState(null)
  const fileInput = useRef(null)

  const [editing, setEditing] = useState(restored?.editing || null)
  const [draftSaved, setDraftSaved] = useState(true)
  const [confirmDelete, setConfirmDelete] = useState(null)
  const [unlocking, setUnlocking] = useState(null) // entry awaiting PIN
  const [pinFor, setPinFor] = useState(null) // { entry, index } private attachment awaiting PIN
  const [unlocked, setUnlocked] = useState({}) // entry_id -> decrypted fields

  const [searchQ, setSearchQ] = useState('')
  const [searchPrivate, setSearchPrivate] = useState(false)
  const [searchPin, setSearchPin] = useState('')
  const [searchResult, setSearchResult] = useState(null)
  const [searching, setSearching] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)
  const [pageError, setPageError] = useState(null)
  const searchRequest = useRef(null)
  useEffect(() => () => searchRequest.current?.abort(), [])
  const closeSearch = () => {
    searchRequest.current?.abort()
    setSearchResult(null)
    setLoadingMore(false)
    setPageError(null)
    setSearching(false)
  }

  const formCategory = editing?.primary_category || cat
  const meaningful = Boolean(pendingId || editing || form.goal_id || form.title || form.content || form.tags || form.mood !== 3 ||
    Object.values(extra).some((value) => value !== '' && value != null) || aiAllowed)
  const privateForm = isPrivate || editing?.is_private
  const unprotected = Boolean((meaningful && (privateForm || !draftSaved)) || file || busy)

  // Persist immediately after a committed form change, including the last keystroke.
  useLayoutEffect(() => {
    const snapshot = !privateForm && meaningful ? {
      cat, form, extra, aiAllowed, requestId, pendingId,
      editing: editing ? {
        id: editing.id, categories: editing.categories, primary_category: editing.primary_category,
        updated_at: editing.updated_at, is_private: false,
      } : null,
    } : null
    setDraftSaved(writeDraft(key, snapshot))
  }, [key, cat, form, extra, aiAllowed, editing, privateForm, meaningful, requestId, pendingId])

  const blocker = useBlocker(unprotected && !busy)
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    if (window.confirm('私密内容、附件或未能写入本地的草稿可能丢失，确定离开？')) blocker.proceed()
    else blocker.reset()
  }, [blocker])
  useEffect(() => {
    if (!unprotected) return
    const warn = (event) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [unprotected])

  useEffect(() => {
    closeSearch()
    setSearchPin('')
    setUnlocked({})
  }, [linkedId])
  useEffect(() => {
    if (linkedId && !entriesLoading) document.getElementById('linked-record')?.scrollIntoView({ block: 'center' })
  }, [linkedId, entriesLoading])

  const pickCat = (c) => {
    if (busy || pendingId) return
    if (c !== cat && (editing || file || privateForm) && meaningful && !window.confirm('切换分类会放弃当前编辑，确定切换？')) return
    if (linkedId) setParams({}, { replace: true })
    if (c === cat) return
    if (editing) resetForm()
    setCat(c)
    setExtra({ ...EXTRA_TEMPLATES[c] })
    setUnlocked({})
    setSearchPin('')
    closeSearch()
    setSearchQ('')
    setMsg(null)
  }

  const resetForm = () => {
    setPendingId(null)
    setRequestId(newId())
    setForm({ title: '', content: '', mood: 3, tags: '' })
    setExtra({ ...EXTRA_TEMPLATES[cat] })
    setIsPrivate(false)
    setPin('')
    setAiAllowed(false)
    setFile(null)
    if (fileInput.current) fileInput.current.value = ''
    setEditing(null)
  }

  const startEdit = (entry) => {
    if ((meaningful || file) && !window.confirm('当前草稿将被替换，确定编辑这条记录？')) return
    resetForm()
    setEditing(entry)
    setPin('')
    setForm({
      title: entry.title || '', content: entry.content || '', mood: entry.mood ?? 3,
      tags: (entry.tags || []).join(' '), goal_id: entry.goal_id ?? null,
    })
    setExtra({ ...EXTRA_TEMPLATES[entry.primary_category], ...(entry.extra_json || {}) })
    setIsPrivate(entry.is_private)
    setAiAllowed(entry.ai_allowed)
    setMsg(null)
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  const saveBlob = async (response, fallbackName) => {
    const disposition = response.headers.get('Content-Disposition') || ''
    const match = disposition.match(/filename\*=UTF-8''([^;]+)/)
    let name = fallbackName
    try { if (match) name = decodeURIComponent(match[1]) } catch { /* keep fallback */ }
    const url = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    link.href = url
    link.download = name
    link.click()
    URL.revokeObjectURL(url)
  }

  const submit = async (event) => {
    event.preventDefault()
    if (busy || (pendingId && !file)) return
    setBusy(true)
    setMsg(null)
    try {
      const fields = {
        categories: editing ? editing.categories : [cat],
        goal_id: privateForm ? null : form.goal_id ?? null,
        title: form.title || null,
        content: form.content || null,
        mood: editing ? (form.mood || null) : form.mood,
        tags: form.tags ? form.tags.split(/[,，\s]+/).filter(Boolean) : null,
        extra_json: extra,
      }
      if (editing) {
        await api.put(`/api/entries/${editing.id}`, {
          ...fields, ai_allowed: privateForm ? false : aiAllowed,
          expected_updated_at: editing.updated_at,
          ...(editing.is_private && { pin }),
        })
        setMsg({ text: '已保存修改。' })
      } else {
        const created = pendingId ? { id: pendingId } : await api.post('/api/entries', {
          request_id: requestId,
          ...fields, is_private: isPrivate, ai_allowed: isPrivate ? false : aiAllowed,
          pin: isPrivate ? pin : null,
        })
        if (file) {
          setPendingId(created.id)
          const fd = new FormData()
          fd.append('upload_id', requestId)
          fd.append('file', file)
          if (isPrivate) fd.append('pin', pin)
          await api.postForm(`/api/entries/${created.id}/attachments`, fd)
        }
        setMsg({ text: '已保存。' })
      }
      // 列表接口不返回私密明文，保存后重新锁定，避免继续展示或编辑旧内容。
      setUnlocked({})
      closeSearch()
      setSearchQ('')
      setSearchPin('')
      resetForm()
      if (linkedId && !editing) setParams({}, { replace: true })
      else await page.load()
    } catch (ex) {
      setMsg({ text: ex.message, error: true })
    } finally {
      setBusy(false)
    }
  }

  const search = async (event, more = false) => {
    event?.preventDefault()
    const q = searchQ.trim()
    if (!q) { closeSearch(); return }
    if (more && (!searchResult?.next || searchResult.q !== q)) return
    searchRequest.current?.abort()
    const request = new AbortController()
    searchRequest.current = request
    const { signal } = request
    setPageError(null)
    setLoadingMore(more)
    setSearching(!more)
    if (!more) setMsg(null)
    try {
      const r = await api.post('/api/entries/search', {
        q, limit: 30,
        ...(more ? { after_id: searchResult.next } : searchPrivate && searchPin ? { pin: searchPin } : {}),
      }, { signal })
      // A PIN and decrypted hits never travel with a subsequent public page.
      if (!signal.aborted) setSearchResult(current => ({
        q, next: r.next_after,
        items: more ? [...current.items, ...r.results] : [...r.results, ...r.private_hits],
      }))
    } catch (ex) {
      if (!signal.aborted) {
        if (more) setPageError(ex.message)
        else setMsg({ text: ex.message, error: true })
      }
    } finally {
      if (!signal.aborted) {
        setSearching(false)
        setLoadingMore(false)
      }
    }
  }

  const download = async (entry, index) => {
    if (entry.is_private) { setPinFor({ entry, index }); return }
    try {
      const response = await fetch(`/api/entries/${entry.id}/attachments/${index}`, {
        headers: { Authorization: `Bearer ${getToken()}` },
      })
      if (!response.ok) throw new Error(`下载失败（${response.status}）`)
      await saveBlob(response, attachmentName(entry.attachments[index]))
    } catch (ex) {
      setMsg({ text: ex.message, error: true })
    }
  }

  const downloadPrivate = async (pinValue) => {
    const { entry, index } = pinFor
    const response = await fetch(`/api/entries/${entry.id}/attachments/${index}`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${getToken()}`, 'Content-Type': 'application/json' },
      body: JSON.stringify({ pin: pinValue }),
    })
    if (!response.ok) {
      const data = await response.json().catch(() => null)
      throw new Error(data?.detail || `下载失败（${response.status}）`)
    }
    await saveBlob(response, attachmentName(entry.attachments[index]))
    setPinFor(null)
  }

  const list = searchResult?.items || page.items
  // Row clicks must still check the latest form and file before replacing a draft.
  const listActions = useRef(null)
  useLayoutEffect(() => {
    listActions.current = { startEdit, setUnlocking, setConfirmDelete, download }
  })

  return (
    <Page title="记录" desc="六类生活记录，私密内容用 PIN 加密保存。">
      <Segmented label="记录分类" options={CATEGORIES} value={cat} onChange={pickCat} />

      <Notice notice={msg} />
      {!meaningful && !file && !busy && <DraftShelf storageKey={key} />}
      {pendingId && <p role="status" className="notice">正文已保存。请重试上传附件，或结束上传保留正文。</p>}

      <form className="card form-stack entry-form" onSubmit={submit}>
        <div className="section-heading"><h2>{editing ? '编辑' : '写一条'}{CATEGORY_CN[formCategory]}记录</h2></div>
        <fieldset className="entry-fields form-stack" disabled={busy || !!pendingId}>
          <div className="row">
            <Field label="标题（可空）" className="grow">
              <input maxLength={256} value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} />
            </Field>
            <Field label="心情" className="mood-field">
              <select value={form.mood} onChange={(e) => setForm({ ...form, mood: +e.target.value })}>
                {[1, 2, 3, 4, 5].map((m) => <option key={m} value={m}>{m} · {MOOD_LABEL[m]}</option>)}
              </select>
            </Field>
          </div>
          {!privateForm && <GoalField goals={goals} value={form.goal_id} onChange={goal_id => setForm({ ...form, goal_id })} />}
          <Field label="内容">
            <textarea placeholder="记录内容…" value={form.content}
              onChange={(e) => setForm({ ...form, content: e.target.value })} />
          </Field>
          <div className="field-grid">
            <Field label="标签">
              <input placeholder="空格分隔" value={form.tags} onChange={(e) => setForm({ ...form, tags: e.target.value })} />
            </Field>
            {Object.entries(CATEGORY_FIELDS[formCategory]).map(([key, [name, type]]) => (
              <Field key={key} label={name}>
                <input type={type} value={extra[key] ?? ''} min={type === 'number' ? 0 : undefined}
                  max={type === 'number' ? 600 : undefined}
                  onChange={(e) => setExtra({ ...extra, [key]: e.target.value })} />
              </Field>
            ))}
          </div>
        </fieldset>
        <div className="row">
          {!editing && <Check disabled={busy || !!pendingId} label="私密" checked={isPrivate} onChange={e => {
            setIsPrivate(e.target.checked)
            if (e.target.checked) setAiAllowed(false)
          }} />}
          {(isPrivate || (editing && editing.is_private)) && (
            <input type="password" aria-label="PIN" className="pin-input" autoComplete="off"
              placeholder={editing ? 'PIN（保存时重新加密）' : 'PIN（至少 6 位）'} value={pin}
              onChange={(e) => setPin(e.target.value)} />)}
            {privateForm ? <small className="muted">私密记录不参与 AI</small>
              : <Check disabled={busy || !!pendingId} label="允许 AI 使用" checked={aiAllowed} onChange={(e) => setAiAllowed(e.target.checked)} />}
          {!editing && <>
            <button type="button" className="ghost" onClick={() => fileInput.current.click()}>
              <Icon name="paperclip" />附件
            </button>
            <input ref={fileInput} type="file" aria-label="附件" hidden
              onChange={(e) => setFile(e.target.files[0])} />
            {file && <span className="muted">{file.name}</span>}
          </>}
          {pendingId && <button type="button" className="text-button" disabled={busy}
            onClick={() => { resetForm(); load() }}>结束上传</button>}
          {!pendingId && (editing || meaningful || file) && <button type="button" className="text-button" onClick={() => {
            if (window.confirm('确定放弃当前草稿？')) resetForm()
          }} disabled={busy}>放弃草稿</button>}
          <button type="submit" title={pendingId ? '仅重试上传附件' : undefined} disabled={busy || (!!pendingId && !file)}>{editing ? '保存修改' : '保存'}</button>
        </div>
        <p className="muted" role="status">{privateForm ? '私密内容仅保留在当前页面，请及时保存。'
          : !draftSaved ? '无法写入本地草稿，请及时保存。'
          : meaningful ? '草稿已保存在本机浏览器。' : '公开记录会自动保留本地草稿。'}{file && ' 附件不会保存到草稿。'}</p>
      </form>

      <section className="card" id="linked-record">
        {linkedId && <div className="section-heading"><strong>来自目标资料</strong>
          <button type="button" className="text-button" onClick={() => { closeSearch(); setParams({}, { replace: true }) }}>返回分类列表</button>
        </div>}
        <form className="list-toolbar" onSubmit={search} role="search" aria-label="搜索记录">
          <input type="search" aria-label="搜索关键词" placeholder="全文搜索（中文建议至少三个字）" value={searchQ}
            onChange={(e) => { closeSearch(); setSearchQ(e.target.value) }} />
          <Check label="含私密" checked={searchPrivate} disabled={searching} onChange={(e) => {
            setSearchPrivate(e.target.checked)
            setSearchPin('')
            closeSearch()
          }} />
          {searchPrivate && (
            <input type="password" aria-label="PIN" className="pin-input" autoComplete="off" placeholder="输入 PIN"
              value={searchPin} onChange={(e) => { closeSearch(); setSearchPin(e.target.value) }} />)}
          <button type="submit" className="ghost" disabled={searching}>
            <Icon name="search" />{searching ? '搜索中…' : '搜索'}
          </button>
          {searchResult && <button type="button" className="text-button"
            onClick={() => { closeSearch(); setSearchQ(''); setSearchPin('') }}>返回列表</button>}
        </form>
        <div className="section-heading"><h2>{searchResult ? '搜索结果' : `${CATEGORY_CN[cat]}记录`}</h2></div>
        {entriesLoading && !searchResult && <p className="muted" role="status">正在加载记录…</p>}
        <EntryList list={list} fromSearch={Boolean(searchResult)} unlocked={unlocked}
          goals={goals} actions={listActions} />
        {searchResult?.next && <MoreRows cursor={searchResult.next} pending={loadingMore || searching}
          error={pageError} onLoad={() => search(null, true)}>加载更多公开记录</MoreRows>}
        {!searchResult && (page.next || page.error) &&
          <MoreRows key={page.url} cursor={page.next?.before_id} pending={page.pending || searching}
            error={page.error} onLoad={page.more}>加载更多{CATEGORY_CN[cat]}记录</MoreRows>}
        {!entriesLoading && (searchResult || !page.error) && list.length === 0 && <EmptyState>
          {searchResult ? '没有匹配的记录。' : linkedId ? '关联的记录不存在。' : `还没有${CATEGORY_CN[cat]}记录，从上面写下第一条。`}
        </EmptyState>}
      </section>

      <PromptModal open={Boolean(unlocking)} title="解锁私密记录" label="输入 PIN" type="password" confirm="解锁"
        onSubmit={async (pinValue) => {
          const data = await api.post(`/api/entries/unlock/${unlocking.id}`, { pin: pinValue })
          setUnlocked((current) => ({ ...current, [unlocking.id]: data }))
          setUnlocking(null)
        }}
        onClose={() => setUnlocking(null)} />

      <PromptModal open={Boolean(pinFor)} title="下载私密附件" label="输入 PIN" type="password" confirm="下载"
        description={pinFor ? attachmentName(pinFor.entry.attachments[pinFor.index]) : ''}
        onSubmit={downloadPrivate} onClose={() => setPinFor(null)} />

      <ConfirmModal open={Boolean(confirmDelete)} title="删除这条记录？"
        body={confirmDelete?.is_private ? '这条私密记录及其附件会一并删除。' : '这条记录及其附件会一并删除。'}
        confirm="删除" danger
        onConfirm={async () => {
          const entry = confirmDelete
          setConfirmDelete(null)
          try {
            await api.del(`/api/entries/${entry.id}`)
            setUnlocked({})
            if (editing?.id === entry.id || pendingId === entry.id) resetForm()
            setSearchResult(current => current && {
              ...current, items: current.items.filter((item) => item.id !== entry.id),
            })
            page.remove(entry.id)
            setMsg({ text: '已删除。' })
          } catch (ex) {
            setMsg({ text: ex.message, error: true })
          }
        }}
        onCancel={() => setConfirmDelete(null)} />
    </Page>
  )
}
