import React, { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { Icon } from './Icon.jsx'
import { parseQuickInput } from '../lib/parse.js'
import ActionEditor from './ActionEditor.jsx'
import { NAV_ITEMS } from '../lib/navigation.js'
import { DialogFrame, useReturnFocus } from './Modal.jsx'

const SCOPES = { all: '全部', todos: '待办', goals: '目标', notes: '笔记', entries: '记录' }
const EMPTY = { todos: [], goals: [], notes: [], entries: [] }

export function CommandPalette({ onClose }) {
  useReturnFocus()
  const navigate = useNavigate()
  const [search, setSearch] = useState({ query: '', scope: 'all', pages: [] })
  const { query, scope, pages } = search
  const [response, setResponse] = useState(null)
  const [adding, setAdding] = useState(null)
  const [composing, setComposing] = useState(false)
  const [cursor, setCursor] = useState(0)
  const inputRef = useRef(null)
  const listRef = useRef(null)
  const term = query.trim()
  const all = scope === 'all'
  const tooLong = Array.from(term).length > 120
  const hint = tooLong && (scope === 'entries' || scope === 'notes') ? '搜索记录或笔记请使用 120 字以内的关键词。'
    : !term && scope === 'entries' ? '输入关键词搜索公开记录。' : ''

  useEffect(() => {
    if (composing || hint) return
    const request = new AbortController()
    const { signal } = request
    const timer = setTimeout(async () => {
      try {
        const result = await api.post('/api/search/quick', { q: term, scope, after: pages.at(-1) }, { signal })
        if (!signal.aborted) setResponse({ ...result, search })
      } catch {
        if (!signal.aborted) setResponse({ ...EMPTY, search, failed: true })
      }
    }, term && search.debounce ? 80 : 0)
    return () => { request.abort(); clearTimeout(timer) }
  }, [search, composing, hint, term, scope, pages])

  // Object identity also distinguishes A → B → A and retries of the same page.
  const data = response?.search === search && !composing ? response : null
  const loading = !hint && !data
  const items = useMemo(() => {
    const result = []
    if (all) {
      for (const [to, label, icon] of NAV_ITEMS) {
        if (!term || label.includes(term) || to.includes(term.toLowerCase())) {
          result.push({ key: `nav-${to}`, icon, label, run: () => navigate(to) })
        }
      }
    }
    if (!data) return result
    for (const t of data.todos) {
      result.push({
        key: 'todo-' + t.id, icon: 'check', label: '待办 · ' + t.title,
        hint: t.status === 'waiting' ? '等待中' : t.date + (t.status === 'done' ? ' · 已完成' : ''),
        run: () => navigate('/agenda?action=' + t.id),
      })
    }
    for (const g of data.goals) {
      result.push({ key: 'goal-' + g.id, icon: 'goal', label: '目标 · ' + g.title,
        run: () => navigate('/goals?goal=' + g.id) })
    }
    for (const n of data.notes) {
      result.push({ key: 'note-' + n.id, icon: 'knowledge', label: '笔记 · ' + n.title,
        hint: n.folder, run: () => navigate('/knowledge?note=' + n.id) })
    }
    for (const r of data.entries) {
      result.push({ key: 'entry-' + r.id, icon: 'records', label: '记录 · ' + (r.title || r.content?.slice(0, 32) || '无标题'),
        run: () => navigate('/records?entry=' + r.id) })
    }
    if (all && term && !data.failed) {
      const parsed = parseQuickInput(term)
      result.push({ key: 'add-todo', icon: 'plus', label: '新建待办「' + (parsed.title || term) + '」',
        hint: '核对后添加', action: { ...parsed, title: parsed.title || term } })
    }
    return result
  }, [all, term, data, navigate])

  useEffect(() => {
    listRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' })
  }, [cursor, data, adding])

  if (adding) return <ActionEditor item={adding} today={data?.today} onClose={() => setAdding(null)}
    onSaved={item => { navigate('/agenda?action=' + item.id); onClose() }} />

  function choose(item) {
    if (!item || composing) return
    if (item.action) setAdding(item.action)
    else { item.run(); onClose() }
  }

  function change(patch) {
    setCursor(0)
    setSearch({ query, scope, pages: [], ...patch })
    inputRef.current?.focus({ preventScroll: true })
    if (listRef.current) listRef.current.scrollTop = 0
  }

  function turn(forward) {
    if (forward ? data?.next : pages.length) {
      change({ pages: forward ? [...pages, data.next] : pages.slice(0, -1) })
    }
  }

  const onKey = (event) => {
    if (composing || event.nativeEvent.isComposing || event.keyCode === 229) return
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      const step = event.key === 'ArrowDown' ? 1 : -1
      setCursor(c => Math.max(0, Math.min(c + step, items.length - 1)))
    } else if (event.key === 'Enter') {
      event.preventDefault()
      if (!loading) choose(items[cursor])
    } else if (!all && (event.key === 'PageDown' || event.key === 'PageUp')) {
      event.preventDefault()
      turn(event.key === 'PageDown')
    }
  }

  const paging = !all && (pages.length > 0 || data?.next)
  const missing = data?.unavailable?.map(key => SCOPES[key]).join('、')
  const status = composing ? '输入中…' : loading ? '正在检索…'
    : hint || (data?.failed ? '' : !items.length ? '没有匹配的' + SCOPES[scope] : '')
  const tips = tooLong ? '仅搜索待办和目标' : data?.more?.length ? '选择分类查看更多'
    : !term && scope === 'todos' ? '今天的待办' : '↑↓ 选择 · Enter 打开 · Esc 关闭'

  return (
    <DialogFrame onClose={onClose} command width={620} label="命令面板">
      <div className="cmd-query">
        <Icon name="search" />
        <input ref={inputRef} className="cmd-input" role="combobox" aria-autocomplete="list" aria-controls="command-results"
          aria-expanded="true" aria-activedescendant={items[cursor] ? 'cmd-' + items[cursor].key : undefined}
          aria-label="全局搜索关键词" placeholder="搜索待办、目标、笔记、记录…"
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={event => {
            setComposing(false)
            change({ query: event.currentTarget.value })
          }}
          value={query} onChange={event => {
            const { inputType, data } = event.nativeEvent
            const debounce = inputType !== 'insertFromPaste' && !(data?.length > 1)
            change({ query: event.target.value, debounce })
          }} onKeyDown={onKey}
          maxLength={256} autoComplete="off" />
        {query && <button type="button" className="icon-button" aria-label="清空搜索" onClick={() => change({ query: '' })}>
          <Icon name="close" />
        </button>}
      </div>
      <div className="cmd-scopes" role="group" aria-label="搜索范围">
        {Object.entries(SCOPES).map(([key, label]) => (
          <button type="button" key={key} aria-pressed={scope === key} className={scope === key ? 'active' : ''}
            onClick={() => scope !== key ? change({ scope: key }) : inputRef.current?.focus()}>
            {label}
          </button>
        ))}
      </div>
      <div ref={listRef} id="command-results" className="cmd-list" role="listbox" aria-label="结果" aria-busy={loading}>
        {items.map((item, index) => (
          <button key={item.key} tabIndex={-1} id={'cmd-' + item.key} type="button" role="option" aria-selected={index === cursor}
            className={'cmd-item' + (index === cursor ? ' active' : '')}
            onPointerMove={event => {
              // A new result under a stationary pointer must not redirect Enter.
              if (event.pointerType === 'mouse' && (event.movementX || event.movementY)) setCursor(index)
            }}
            onClick={() => choose(item)}>
            <Icon name={item.icon} />
            <span className="cmd-label">{item.label}</span>
            {item.hint && <span className="muted">{item.hint}</span>}
          </button>
        ))}
        {status && <div className="cmd-empty muted" role="status">{status}</div>}
      </div>
      <div className="cmd-foot muted">
        {data?.failed ? <>
          <span role="alert">{missing || '搜索'}暂不可用</span>
          <button type="button" className="ghost" onClick={() => change({ pages })}>重试</button>
        </> : paging ? <>
          <button type="button" className="ghost" aria-label="上一页" disabled={!pages.length} onClick={() => turn(false)}>
            <span className="page-word">上一页</span>
            <span className="page-arrow"><Icon name="chevronLeft" /></span>
          </button>
          <span role="status">第 {pages.length + 1} 页</span>
          <button type="button" className="ghost" aria-label="下一页" disabled={!data?.next} onClick={() => turn(true)}>
            <span className="page-word">下一页</span>
            <span className="page-arrow"><Icon name="chevronRight" /></span>
          </button>
        </> : <span>{tips}</span>}
        <button type="button" className="text-button" onClick={onClose}>关闭</button>
      </div>
    </DialogFrame>
  )
}
