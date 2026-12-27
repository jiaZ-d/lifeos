import React, { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { Icon } from './Icon.jsx'
import { parseQuickInput } from '../lib/parse.js'
import ActionEditor from './ActionEditor.jsx'

const NAV_ITEMS = [
  ['/agenda', '待办安排', 'calendar'],
  ['/', '今日', 'today'], ['/goals', '目标', 'goal'], ['/board', '看板', 'board'],
  ['/records', '记录', 'records'], ['/knowledge', '知识库', 'knowledge'],
  ['/timeline', '时间轴', 'timeline'], ['/stats', '统计', 'stats'],
  ['/projections', '未来推演', 'projections'], ['/settings', '设置', 'settings'],
]

// 全局命令面板（Ctrl+K）：导航 + 跨待办/目标/笔记的搜索 + 快捷新建待办。
export function CommandPalette({ onClose }) {
  const navigate = useNavigate()
  const [query, setQuery] = useState('')
  const [data, setData] = useState(null)
  const [adding, setAdding] = useState(null)
  const [composing, setComposing] = useState(false)
  const [cursor, setCursor] = useState(0)
  const inputRef = useRef(null)
  const immediate = useRef(false)
  const term = query.trim()

  useEffect(() => {
    if (!adding) inputRef.current?.focus()
  }, [adding])

  useEffect(() => {
    if (composing) return
    const request = new AbortController()
    const { signal } = request
    const timer = setTimeout(async () => {
      try {
        const result = await api.post('/api/search/quick', { q: term }, { signal })
        if (!signal.aborted) setData({ ...result, term })
      } catch {
        if (!signal.aborted) setData({ term, todos: [], goals: [], notes: [], entries: [], failed: true })
      }
      if (!signal.aborted) setCursor(0)
    }, term && !immediate.current ? 80 : 0)
    return () => { request.abort(); clearTimeout(timer) }
  }, [term, composing])

  const loading = data?.term !== term
  const items = useMemo(() => {
    const query_ = query.trim()
    const q = query_.toLowerCase()
    const result = []
    for (const [to, label, icon] of NAV_ITEMS) {
      if (!q || label.includes(query_) || to.includes(q)) {
        result.push({ key: `nav-${to}`, icon, label, run: () => navigate(to) })
      }
    }
    if (loading) return result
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
    if (term) {
      const parsed = parseQuickInput(term)
      result.push({ key: 'add-todo', icon: 'plus', label: '新建待办「' + (parsed.title || term) + '」',
        hint: '核对后添加', action: { ...parsed, title: parsed.title || term } })
    }
    return result
  }, [query, term, data, loading, navigate])

  useEffect(() => {
    inputRef.current?.parentElement.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' })
  }, [cursor, data])

  if (adding) return <ActionEditor item={adding} today={data?.today} onClose={() => setAdding(null)}
    onSaved={item => { navigate('/agenda?action=' + item.id); onClose() }} />

  function choose(item) {
    if (!item) return
    if (item.action) setAdding(item.action)
    else { item.run(); onClose() }
  }

  const onKey = (event) => {
    if (event.nativeEvent.isComposing) return
    if (event.key === 'Escape') onClose()
    else if (event.key === 'ArrowDown') {
      event.preventDefault()
      setCursor(c => Math.max(0, Math.min(c + 1, items.length - 1)))
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      setCursor((c) => Math.max(c - 1, 0))
    } else if (event.key === 'Enter') {
      event.preventDefault()
      if (!loading) choose(items[cursor])
    }
  }

  return (
    <div className="modal-overlay cmd-overlay"
      onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <div className="cmd-panel" role="dialog" aria-modal="true" aria-label="命令面板"
        onKeyDown={e => {
          if (e.key === 'Escape' && e.target !== inputRef.current) onClose()
          if (e.key === 'Tab') {
            e.preventDefault()
            const close = e.currentTarget.querySelector('.cmd-foot button')
            if (e.target === inputRef.current) close?.focus()
            else inputRef.current?.focus()
          }
        }}>
        <input ref={inputRef} className="cmd-input" role="combobox" aria-autocomplete="list" aria-controls="command-results"
          aria-expanded="true" aria-activedescendant={items[cursor] ? 'cmd-' + items[cursor].key : undefined}
          aria-label="全局搜索关键词" placeholder="搜索待办、目标、记录、笔记…"
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={() => { immediate.current = true; setComposing(false) }}
          value={query} onChange={event => {
            // A committed phrase or paste is ready to search. Coalesce successive keystrokes only.
            immediate.current = event.nativeEvent.inputType === 'insertFromPaste' || event.nativeEvent.data?.length > 1
            setQuery(event.target.value)
            setCursor(0)
          }} onKeyDown={onKey}
          maxLength={256} />
        <div id="command-results" className="cmd-list" role="listbox" aria-label="结果">
          {items.map((item, index) => (
            <button key={item.key} tabIndex={-1} id={'cmd-' + item.key} type="button" role="option" aria-selected={index === cursor}
              className={`cmd-item ${index === cursor ? 'active' : ''}`}
              onPointerMove={event => {
                // Inserting a new result under a stationary pointer must not redirect Enter.
                if (event.movementX || event.movementY) setCursor(index)
              }}
              onClick={() => choose(item)}>
              <Icon name={item.icon} />
              <span className="cmd-label">{item.label}</span>
              {item.hint && <span className="muted">{item.hint}</span>}
            </button>
          ))}
          {loading && <div className="cmd-empty muted" role="status">正在检索…</div>}
        </div>
        <div className="cmd-foot muted">
          {data?.failed && !loading ? '部分内容暂时无法查询。' : '↑↓ 选择 · Enter 打开 · Esc 关闭'}
          <button type="button" className="text-button" onClick={onClose}>关闭</button>
        </div>
      </div>
    </div>
  )
}
