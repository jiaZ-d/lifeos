import React, { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api.js'
import { Page } from '../components/Page.jsx'
import { Icon } from '../components/Icon.jsx'
import { Segmented } from '../components/Segmented.jsx'
import { EmptyState, Loading, Notice } from '../components/Feedback.jsx'
import DateInput from '../components/DateInput.jsx'
import ActionEditor from '../components/ActionEditor.jsx'
import WorkHistory from '../components/WorkHistory.jsx'
import WaitingAction from '../components/WaitingAction.jsx'
import { RECURRENCE_CN } from '../lib/parse.js'
import { formatDateCN } from '../lib/format.js'

const statusLabels = { waiting: '等待中', open: '待完成', debt: '待重新安排', done: '已完成', given_up: '已放弃' }
const scopes = [['upcoming', '未来 7 天'], ['open', '未完成'], ['waiting', '等待中'], ['all', '全部']]
const limit = 20

export default function Agenda() {
  const [params, setParams] = useSearchParams()
  const target = params.get('action')
  const [query, setQuery] = useState('')
  const scope = scopes.some(([key]) => key === params.get('scope')) ? params.get('scope') : 'upcoming'
  const setScope = value => setParams({ scope: value })
  const [date, setDate] = useState('')
  const [page, setPage] = useState(1)
  const [result, setResult] = useState(null)
  const [revision, setRevision] = useState(0)
  const [notice, setNotice] = useState(null)
  const [error, setError] = useState('')
  const [edit, setEdit] = useState(null)
  const reload = () => setRevision(v => v + 1)

  useEffect(() => {
    setEdit(null)
    setPage(1)
  }, [target])
  useEffect(() => {
    let active = true
    setError('')
    setResult(null)
    const search = new URLSearchParams({ page, limit })
    if (target) search.set('action_id', target)
    else {
      search.set('scope', scope)
      if (date) search.set('day', date)
      if (query.trim()) search.set('q', query.trim())
    }
    const pending = setTimeout(() => {
      api.get('/api/actions/browse?' + search).then(data => {
        if (!active) return
        if (page > 1 && !data.items.length) setPage(Math.max(1, Math.ceil(data.total / limit)))
        else setResult(data)
      }).catch(e => { if (active) setError(e.message) })
    }, query.trim() && !target ? 160 : 0)
    return () => { active = false; clearTimeout(pending) }
  }, [target, scope, query, date, page, revision])

  function reset(next) {
    setScope(next)
    setPage(1)
    setDate('')
    setNotice(null)
  }

  function updated(text) {
    setNotice({ text })
    reload()
  }

  function saved(item) {
    setEdit(null)
    setNotice({ text: <>已保存「{item.title}」，安排在 {item.date}。
      {!target && <Link to={'/agenda?action=' + item.id}>查看待办</Link>}</> })
    reload()
  }

  return <Page title={target ? '待办详情' : '待办安排'} desc={target ? undefined : '核对接下来的安排，也可以按标题和日期找回待办。'}
    actions={<Link className="btn ghost" to="/">返回今日</Link>}>
    <Notice notice={notice} />
    <section className="card agenda" aria-label="待办安排">
      {target ? <button className="text-button" onClick={() => {
        reset('all'); setQuery('')
      }}><Icon name="chevronLeft" />查看全部安排</button> : <>
        <div className="section-heading">
          <Segmented label="浏览范围" options={scopes} value={scope} onChange={reset} />
          <button className="ghost" onClick={() => setEdit({ title: '', minutes: 0, date: date || result?.today })}>
            <Icon name="plus" />新建待办
          </button>
        </div>
        <div className="agenda-query">
          <input type="search" aria-label="搜索待办" maxLength={256} value={query} placeholder="搜索待办标题"
            onChange={e => { setPage(1); setQuery(e.target.value) }} />
          <DateInput aria-label={scope === 'waiting' ? '按下次查看日查找' : '按日期查找'} value={date} onChange={e => {
            setDate(e.target.value); setPage(1); if (e.target.value && scope !== 'waiting') setScope('all')
          }} />
          {date && <button type="button" className="text-button" onClick={() => { setDate(''); setPage(1) }}>清除日期</button>}
        </div>
      </>}
      {error ? <div role="alert" className="notice error">{error} <button className="text-button" onClick={reload}>重试</button></div>
        : !result ? <Loading label="正在读取安排…" /> : !result.items.length ?
          <EmptyState title={target ? '没有找到这条待办。' : scope === 'upcoming' && !query ? '未来 7 天还没有安排。' : '没有符合条件的待办。'}
            action={!target && (scope !== 'all' || query || date) &&
              <button className="text-button" onClick={() => { reset('all'); setQuery('') }}>查看全部待办</button>} />
          : <>
            {!target && <p className="muted" role="status">共 {result.total} 条{scope === 'upcoming' ? ' · 从明天起算' : ''}</p>}
            {result.items.map(item => <article className="agenda-item" key={item.id}>
              <div>
                <div className="row">
                  <strong>{item.title}</strong>
                  <span className="badge">{statusLabels[item.status]}</span>
                  {item.recurrence && <span className="badge">{RECURRENCE_CN[item.recurrence]}</span>}
                </div>
                <small className="muted">{[item.date === result.today ? '今天' : item.date + ' · ' + formatDateCN(item.date).split(' ').at(-1),
                  item.minutes ? '预计 ' + item.minutes + ' 分钟' : '不限时',
                  !item.recorded_minutes && item.actual_minutes && '实际 ' + item.actual_minutes + ' 分钟', item.goal_title, item.task_title].filter(Boolean).join(' · ')}</small>
                {item.reserve_date && <div className="resume-note">另在 {item.reserve_date} 预留 {item.reserve_minutes} 分钟</div>}
            {item.status === 'waiting' && <div className="resume-note">
                  {item.wait_reason && <span>{item.wait_reason} · </span>}{item.check_on ? item.check_on + ' 再查看' : '暂未设查看日期'}
                </div>}
                {item.status === 'open' && item.resume_note && <div className="resume-note">接着做 · {item.resume_note}</div>}
                <WorkHistory action={item} completed={item.status === 'done'} onSaved={reload} />
                {target && item.original_date && (item.original_date !== item.date || item.original_minutes !== item.minutes) &&
                  <p className="muted">原计划 {item.original_date} · {item.original_minutes || '不限时'}{item.original_minutes ? ' 分钟' : ''}</p>}
              </div>
              <div className="agenda-ops">
              {item.status === 'open' && <button type="button" className="ghost" onClick={() => setEdit(item)}
                aria-label={'编辑待办 · ' + item.title}><Icon name="edit" />编辑</button>}
              {item.status !== 'done' && item.status !== 'given_up' &&
                <WaitingAction item={item} today={result.today} onSaved={updated} />}
              {['waiting', 'debt'].includes(item.status) &&
                <WaitingAction item={item} today={result.today} resume onSaved={updated} />}
              </div>
            </article>)}
            {result.total > limit && <div className="row">
              <button className="ghost" disabled={page === 1} onClick={() => setPage(page - 1)}>上一页</button>
              <span>{page} / {Math.ceil(result.total / limit)}</span>
              <button className="ghost" disabled={page * limit >= result.total} onClick={() => setPage(page + 1)}>下一页</button>
            </div>}
          </>}
    </section>
    {edit && <ActionEditor item={edit} today={result?.today} onSaved={saved} onClose={() => setEdit(null)} />}
  </Page>
}
