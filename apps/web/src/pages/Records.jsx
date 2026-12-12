import React, { useEffect, useRef, useState } from 'react'
import { api, getToken } from '../api.js'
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

// 附件存的文件名带 uuid 前缀，展示原始名称
function attachmentName(rel) {
  const base = rel.split('/').pop()
  return /^[0-9a-f]{32}_/.test(base) ? base.slice(33) : base
}

export default function Records() {
  const [cat, setCat] = useState('work')
  const [entries, setEntries] = useState([])
  const [entriesLoading, setEntriesLoading] = useState(true)
  const [form, setForm] = useState({ title: '', content: '', mood: 3, tags: '' })
  const [extra, setExtra] = useState({ ...EXTRA_TEMPLATES.work })
  const [isPrivate, setIsPrivate] = useState(false)
  const [pin, setPin] = useState('')
  const [aiAllowed, setAiAllowed] = useState(true)
  const [msg, setMsg] = useState(null) // { text, error? }
  const [busy, setBusy] = useState(false)
  const [file, setFile] = useState(null)
  const fileInput = useRef(null)

  const [editing, setEditing] = useState(null) // entry being edited
  const [confirmDelete, setConfirmDelete] = useState(null)
  const [unlocking, setUnlocking] = useState(null) // entry awaiting PIN
  const [pinFor, setPinFor] = useState(null) // { entry, index } private attachment awaiting PIN
  const [unlocked, setUnlocked] = useState({}) // entry_id -> decrypted fields

  const [searchQ, setSearchQ] = useState('')
  const [searchPrivate, setSearchPrivate] = useState(false)
  const [searchPin, setSearchPin] = useState('')
  const [searchResult, setSearchResult] = useState(null)
  const [searching, setSearching] = useState(false)

  const label = CATEGORY_CN[cat]

  const load = async () => {
    setEntriesLoading(true)
    try {
      setEntries(await api.get(`/api/entries?category=${cat}&limit=50`))
    } catch (error) {
      setMsg({ text: error.message, error: true })
    } finally {
      setEntriesLoading(false)
    }
  }
  useEffect(() => { load() }, [cat])

  const pickCat = (c) => {
    setCat(c)
    setExtra({ ...EXTRA_TEMPLATES[c] })
    setSearchResult(null)
    setSearchQ('')
    setEditing(null)
    setMsg(null)
  }

  const resetForm = () => {
    setForm({ title: '', content: '', mood: 3, tags: '' })
    setExtra({ ...EXTRA_TEMPLATES[cat] })
    setIsPrivate(false)
    setPin('')
    setAiAllowed(true)
    setFile(null)
    setEditing(null)
  }

  const startEdit = (entry) => {
    setEditing(entry)
    setForm({
      title: entry.title || '', content: entry.content || '', mood: entry.mood ?? 3,
      tags: (entry.tags || []).join(' '),
    })
    setExtra({ ...EXTRA_TEMPLATES[cat], ...(entry.extra_json || {}) })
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
    setBusy(true)
    setMsg(null)
    try {
      const fields = {
        categories: [cat],
        title: form.title || null,
        content: form.content || null,
        mood: editing ? (form.mood || null) : form.mood,
        tags: form.tags ? form.tags.split(/[,，\s]+/).filter(Boolean) : null,
        extra_json: extra,
      }
      if (editing) {
        await api.put(`/api/entries/${editing.id}`, {
          ...fields, ai_allowed: aiAllowed,
          ...(editing.is_private && { pin }),
        })
        setMsg({ text: '已保存修改。' })
      } else {
        const created = await api.post('/api/entries', {
          ...fields, is_private: isPrivate, ai_allowed: aiAllowed,
          pin: isPrivate ? pin : null,
        })
        if (file) {
          const fd = new FormData()
          fd.append('file', file)
          if (isPrivate) fd.append('pin', pin)
          await api.postForm(`/api/entries/${created.id}/attachments`, fd)
        }
        setMsg({ text: '已保存。' })
      }
      resetForm()
      await load()
    } catch (ex) {
      setMsg({ text: ex.message, error: true })
    } finally {
      setBusy(false)
    }
  }

  const search = async (event) => {
    event.preventDefault()
    if (!searchQ.trim()) { setSearchResult(null); return }
    setSearching(true)
    setMsg(null)
    try {
      const r = await api.post('/api/entries/search', {
        q: searchQ.trim(),
        ...(searchPrivate && searchPin && { pin: searchPin }),
      })
      setSearchResult([...r.results, ...r.private_hits])
    } catch (ex) {
      setMsg({ text: ex.message, error: true })
    } finally {
      setSearching(false)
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

  const list = searchResult || entries

  return (
    <Page title="记录" desc="六类生活记录，私密内容用 PIN 加密保存。">
      <Segmented label="记录分类" options={CATEGORIES} value={cat} onChange={pickCat} />

      <Notice notice={msg} />

      <form className="card form-stack entry-form" onSubmit={submit}>
        <div className="section-heading"><h2>{editing ? `编辑${label}记录` : `写一条${label}记录`}</h2></div>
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
        <Field label="内容">
          <textarea placeholder="记录内容…" value={form.content}
            onChange={(e) => setForm({ ...form, content: e.target.value })} />
        </Field>
        <div className="field-grid">
          <Field label="标签">
            <input placeholder="空格分隔" value={form.tags} onChange={(e) => setForm({ ...form, tags: e.target.value })} />
          </Field>
          {Object.entries(CATEGORY_FIELDS[cat]).map(([key, [name, type]]) => (
            <Field key={key} label={name}>
              <input type={type} value={extra[key] ?? ''} min={type === 'number' ? 0 : undefined}
                max={type === 'number' ? 600 : undefined}
                onChange={(e) => setExtra({ ...extra, [key]: e.target.value })} />
            </Field>
          ))}
        </div>
        <div className="row">
          {!editing && <Check label="私密" checked={isPrivate} onChange={(e) => setIsPrivate(e.target.checked)} />}
          {(isPrivate || (editing && editing.is_private)) && (
            <input type="password" aria-label="PIN" className="pin-input" autoComplete="off"
              placeholder={editing ? 'PIN（保存时重新加密）' : 'PIN（至少 6 位）'} value={pin}
              onChange={(e) => setPin(e.target.value)} />)}
          <Check label="允许 AI 使用" checked={aiAllowed} onChange={(e) => setAiAllowed(e.target.checked)} />
          {!editing && <>
            <button type="button" className="ghost" onClick={() => fileInput.current.click()}>
              <Icon name="paperclip" />附件
            </button>
            <input ref={fileInput} type="file" aria-label="附件" hidden
              onChange={(e) => setFile(e.target.files[0])} />
            {file && <span className="muted">{file.name}</span>}
          </>}
          {editing && <button type="button" className="text-button" onClick={resetForm} disabled={busy}>取消</button>}
          <button type="submit" disabled={busy}>{editing ? '保存修改' : '保存'}</button>
        </div>
      </form>

      <section className="card">
        <form className="list-toolbar" onSubmit={search} role="search" aria-label="搜索记录">
          <input type="search" aria-label="搜索关键词" placeholder="全文搜索（中文建议至少三个字）" value={searchQ}
            onChange={(e) => setSearchQ(e.target.value)} />
          <Check label="含私密" checked={searchPrivate} onChange={(e) => setSearchPrivate(e.target.checked)} />
          {searchPrivate && (
            <input type="password" aria-label="PIN" className="pin-input" autoComplete="off" placeholder="输入 PIN"
              value={searchPin} onChange={(e) => setSearchPin(e.target.value)} />)}
          <button type="submit" className="ghost" disabled={searching}>
            <Icon name="search" />{searching ? '搜索中…' : '搜索'}
          </button>
          {searchResult && <button type="button" className="text-button"
            onClick={() => { setSearchResult(null); setSearchQ('') }}>返回列表</button>}
        </form>
        <div className="section-heading"><h2>{searchResult ? '搜索结果' : `${label}记录`}</h2></div>
        {entriesLoading && !searchResult && <p className="muted" role="status">正在加载记录…</p>}
        {list.map((e) => {
          const decrypted = unlocked[e.id]
          return (
            <div className="entry-item" key={e.id}>
              <div className="entry-copy">
                <div className="head">
                  {e.categories.map((c) => <span key={c} className={`badge cat cat-${c}`}>{CATEGORY_CN[c] || c}</span>)}
                  {e.is_private && <span className="badge warn"><Icon name="lock" size={12} />私密</span>}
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
                {(e.attachments || []).length > 0 && (
                  <div className="attach-chips">
                    {e.attachments.map((rel, index) => (
                      <button type="button" key={rel} className="attach-chip"
                        onClick={() => download(e, index)}>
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
                    ? <button type="button" className="text-button" onClick={() => setUnlocking(e)}>解锁查看</button>
                    : <button type="button" className="icon-button" aria-label="编辑这条记录" title="编辑" onClick={() => startEdit(e)}>
                        <Icon name="edit" />
                      </button>}
                  <button type="button" className="icon-button destructive" aria-label="删除这条记录" title="删除"
                    onClick={() => setConfirmDelete(e)}><Icon name="trash" /></button>
                </div>
              </div>
            </div>
          )
        })}
        {!entriesLoading && list.length === 0 && <EmptyState>
          {searchResult ? '没有匹配的记录。' : `还没有${label}记录，从上面写下第一条。`}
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
            if (searchResult) setSearchResult(searchResult.filter((item) => item.id !== entry.id))
            await load()
            setMsg({ text: '已删除。' })
          } catch (ex) {
            setMsg({ text: ex.message, error: true })
          }
        }}
        onCancel={() => setConfirmDelete(null)} />
    </Page>
  )
}
