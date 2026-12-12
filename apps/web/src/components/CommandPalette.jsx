import React, { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '../api.js'
import { Icon } from './Icon.jsx'
import { parseQuickInput } from '../lib/parse.js'

const NAV_ITEMS = [
  ['/', '今日', 'today'], ['/goals', '目标', 'goal'], ['/board', '看板', 'board'],
  ['/records', '记录', 'records'], ['/knowledge', '知识库', 'knowledge'],
  ['/timeline', '时间轴', 'timeline'], ['/stats', '统计', 'stats'],
  ['/projections', '未来推演', 'projections'], ['/settings', '设置', 'settings'],
]

// 全局命令面板（Ctrl+K）：导航 + 跨待办/目标/笔记的搜索 + 快捷新建待办。
export function CommandPalette({ open, onClose }) {
  const navigate = useNavigate()
  const [query, setQuery] = useState('')
  const [data, setData] = useState({ todos: [], goals: [], notes: [] })
  const [recordHits, setRecordHits] = useState([])
  const [cursor, setCursor] = useState(0)
  const inputRef = useRef(null)

  useEffect(() => {
    if (!open) return undefined
    setQuery('')
    setCursor(0)
    setRecordHits([])
    setData({ todos: [], goals: [], notes: [] })
    inputRef.current?.focus()
    api.get('/api/today').then((t) => setData((d) => ({ ...d, todos: t.actions }))).catch(() => {})
    api.get('/api/goals').then((g) => setData((d) => ({ ...d, goals: g }))).catch(() => {})
    api.get('/api/knowledge/recent?limit=20').then((n) => setData((d) => ({ ...d, notes: n }))).catch(() => {})
    return undefined
  }, [open])

  // 公开记录的全文搜索：防抖，至少两个字
  useEffect(() => {
    if (!open || query.trim().length < 2) {
      setRecordHits([])
      return undefined
    }
    let active = true
    const timer = setTimeout(async () => {
      try {
        const r = await api.post('/api/entries/search', { q: query.trim() })
        if (active) setRecordHits(r.results.slice(0, 5))
      } catch {
        if (active) setRecordHits([])
      }
    }, 200)
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [open, query])

  const items = useMemo(() => {
    const query_ = query.trim()
    const q = query_.toLowerCase()
    const result = []
    for (const [to, label, icon] of NAV_ITEMS) {
      if (!q || label.includes(query_) || to.includes(q)) {
        result.push({ key: `nav-${to}`, icon, label, run: () => navigate(to) })
      }
    }
    for (const t of data.todos) {
      if (!q || t.title.toLowerCase().includes(q)) {
        result.push({
          key: `todo-${t.id}`, icon: 'check', label: `待办：${t.title}`,
          hint: t.status === 'done' ? '已完成' : undefined, run: () => navigate('/'),
        })
      }
    }
    for (const g of data.goals) {
      if (!q || g.title.toLowerCase().includes(q)) {
        result.push({ key: `goal-${g.id}`, icon: 'goal', label: `目标：${g.title}`, run: () => navigate('/goals') })
      }
    }
    for (const n of data.notes) {
      if (!q || n.title.toLowerCase().includes(q)) {
        result.push({
          key: `note-${n.id}`, icon: 'knowledge', label: `笔记：${n.title}`,
          hint: `${n.domain} / ${n.folder}`, run: () => navigate('/knowledge'),
        })
      }
    }
    for (const r of recordHits) {
      result.push({
        key: `record-${r.id}`, icon: 'records',
        label: `记录：${r.title || r.content?.slice(0, 24) || '(无标题)'}`,
        run: () => navigate('/records'),
      })
    }
    if (query_) {
      const parsed = parseQuickInput(query_)
      result.push({
        key: 'add-todo', icon: 'plus', label: `新建待办：「${parsed.title || query_}」`,
        hint: [parsed.minutes ? `${parsed.minutes} 分钟` : '', parsed.date, parsed.recurrence ? '循环' : '']
          .filter(Boolean).join(' · ') || undefined,
        run: async () => {
          await api.post('/api/actions', {
            title: parsed.title || query_, minutes: parsed.minutes || 0,
            ...(parsed.recurrence && { recurrence: parsed.recurrence }),
            ...(parsed.date && { date: parsed.date }),
          })
          navigate('/')
        },
      })
    }
    return result
  }, [query, data, recordHits, navigate])

  useEffect(() => {
    setCursor((c) => Math.min(c, Math.max(0, items.length - 1)))
  }, [items.length])

  if (!open) return null

  const onKey = (event) => {
    if (event.key === 'Escape') onClose()
    else if (event.key === 'ArrowDown') {
      event.preventDefault()
      setCursor((c) => Math.min(c + 1, items.length - 1))
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      setCursor((c) => Math.max(c - 1, 0))
    } else if (event.key === 'Enter') {
      event.preventDefault()
      items[cursor]?.run()
      onClose()
    }
  }

  return (
    <div className="modal-overlay cmd-overlay"
      onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <div className="cmd-panel" role="dialog" aria-modal="true" aria-label="命令面板">
        <input ref={inputRef} className="cmd-input" placeholder="搜索页面、待办、记录、笔记，或直接输入新待办…"
          value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={onKey}
          maxLength={256} />
        <div className="cmd-list" role="listbox" aria-label="结果">
          {items.map((item, index) => (
            <button key={item.key} type="button" role="option" aria-selected={index === cursor}
              className={`cmd-item ${index === cursor ? 'active' : ''}`}
              onMouseEnter={() => setCursor(index)}
              onClick={() => { item.run(); onClose() }}>
              <Icon name={item.icon} />
              <span className="cmd-label">{item.label}</span>
              {item.hint && <span className="muted">{item.hint}</span>}
            </button>
          ))}
          {!items.length && <div className="cmd-empty muted">没有匹配的结果</div>}
        </div>
        <div className="cmd-foot muted">↑↓ 选择 · Enter 执行 · Esc 关闭</div>
      </div>
    </div>
  )
}
