import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'

export function useGoalOptions() {
  const [goals, setGoals] = useState([])
  useEffect(() => {
    let active = true
    api.get('/api/goals/options').then(items => { if (active) setGoals(items) })
      .catch(() => { if (active) setGoals(null) })
    return () => { active = false }
  }, [])
  return goals
}

export function GoalField({ goals, value, onChange, disabled }) {
  if (goals === undefined) return null
  if (!goals) return <small role="alert">关联目标加载失败，已有选择将保留。</small>
  if (!goals.length && !value) return null
  return <label className="goal-field">关联目标
    <select value={value ?? ''} disabled={disabled} onChange={e => onChange(Number(e.target.value) || null)}>
      <option value="">不关联</option>
      {value && !goals.some(g => g.id === value) && <option value={value}>原目标不可用</option>}
      {goals.map(g => <option key={g.id} value={g.id}>{g.title}</option>)}
    </select>
  </label>
}

export function GoalLink({ goals, id }) {
  const goal = goals?.find(g => g.id === id)
  return goal ? <Link className="inline-link goal-ref" to={'/goals?materials=' + id}>目标 · {goal.title}</Link> : null
}

export function GoalMaterials({ goal }) {
  const [page, setPage] = useState(1)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let active = true
    setData(null)
    setError('')
    api.get('/api/goals/' + goal.id + '/materials?page=' + page)
      .then(items => { if (active) setData(items) })
      .catch(e => { if (active) setError(e.message) })
    return () => { active = false }
  }, [goal.id, page, retry])
  return <section className="panel-soft goal-materials" aria-label={goal.title + '的关联资料'}>
    <strong>关联资料</strong>
    {error ? <p role="alert">{error} <button className="text-button" onClick={() => setRetry(n => n + 1)}>重试</button></p>
      : !data ? <small role="status">正在读取资料…</small> : <>
        {!data.items.length && <p className="muted">在记录或笔记编辑页选择「关联目标」，保存后就能从这里打开。</p>}
        {data.items.map(item => <Link className="material-row" key={item.kind + item.id}
          to={item.kind === 'entry' ? '/records?entry=' + item.id : '/knowledge?note=' + item.id}>
          <span className="badge">{item.kind === 'entry' ? '记录' : '笔记'}</span>
          <span>{item.title || '无标题'}</span>
          <small className="muted">{item.updated_at.slice(0, 10)}</small>
        </Link>)}
        {(page > 1 || data.more) && <div className="row">
          <button className="ghost" disabled={page === 1} onClick={() => setPage(page - 1)}>上一页</button>
          第 {page} 页
          <button className="ghost" disabled={!data.more} onClick={() => setPage(page + 1)}>下一页</button>
        </div>}
      </>}
  </section>
}
