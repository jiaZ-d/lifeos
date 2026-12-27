import React, { useEffect, useRef, useState } from 'react'
import MoreRows from '../components/MoreRows.jsx'
import PeriodReport from '../components/PeriodReport.jsx'
import DateInput from '../components/DateInput.jsx'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api.js'
import { Page } from '../components/Page.jsx'
import { Icon } from '../components/Icon.jsx'
import { Markdown } from '../components/Markdown.jsx'
import { Stat } from '../components/Stat.jsx'
import { Segmented } from '../components/Segmented.jsx'
import { Disclosure } from '../components/Disclosure.jsx'
import { EmptyState, Loading, Notice } from '../components/Feedback.jsx'
import { CATEGORY_CN, formatDateCN, formatDayTime, formatRange, localDate, summaryBody } from '../lib/format.js'

const VIEWS = [['day', '日'], ['week', '周'], ['month', '月'], ['year', '年']]

function isoWeekDate(year, week) {
  const jan4 = new Date(Date.UTC(year, 0, 4))
  const day = jan4.getUTCDay() || 7
  const monday = new Date(jan4)
  monday.setUTCDate(jan4.getUTCDate() - day + 1 + (week - 1) * 7)
  return monday.toISOString().slice(0, 10)
}

function jumpAnchor(key, view) {
  if (view === 'day') return key
  if (view === 'week') return isoWeekDate(+key.slice(0, 4), +key.split('W')[1])
  if (view === 'month') return `${key}-01`
  return `${key}-06-01`
}

function AiFlag({ source }) {
  const label = { ai: 'AI 生成', local: '本地生成', edited: '已编辑' }[source] || '历史版本'
  return <span className={`ai-flag ${source === 'ai' ? 'ai' : 'edited'}`}>{label}</span>
}

function EntryItem({ entry, showCats }) {
  return (
    <div className={`tl-item cat-${entry.primary_category}`} key={entry.id}>
      <div className="tl-dot"><Icon name={entry.is_private ? 'lock' : 'records'} size={11} /></div>
      <div className="tl-time">
        {formatDayTime(entry.created_at)}
        {entry.mood != null && !entry.is_private && <span className="muted">心情 {entry.mood}/5</span>}
      </div>
      {entry.is_private
        ? <div className="tl-title tl-lock"><Icon name="lock" size={13} />私密记录 · 解锁后可见</div>
        : <>
            <div className="tl-title">{entry.title}</div>
            {showCats && (entry.categories || []).length > 1 && (
              <div className="tl-cats">
                {entry.categories.map((c) => <span key={c} className={`badge cat cat-${c}`}>{CATEGORY_CN[c] || c}</span>)}
              </div>
            )}
          </>}
    </div>
  )
}

export default function Timeline() {
  const [params] = useSearchParams()
  const week = params.get('week')
  const start = /^\d{4}-\d{2}-\d{2}$/.test(week) && !isNaN(Date.parse(week)) ? week : null
  const [view, setView] = useState(start ? 'week' : 'day')
  const [anchor, setAnchor] = useState(start || localDate)
  const [data, setData] = useState(null)
  const [loadingMore, setLoadingMore] = useState(false)
  const loadingPage = useRef(null)
  const overview = useRef(null)
  const report = useRef(null)
  const [moreError, setMoreError] = useState(null)
  const url = '/api/timeline?view=' + view + '&date=' + anchor + '&limit=50'
  const canLeave = useRef(null)
  const [notice, setNotice] = useState(null) // { text, error? }
  const [collapsed, setCollapsed] = useState({ todos: false, entries: false })
  const toggleSection = (k) => setCollapsed((c) => ({ ...c, [k]: !c[k] }))

  useEffect(() => {
    const request = new AbortController()
    const { signal } = request
    setNotice(null)
    setData(null)
    setLoadingMore(false)
    setMoreError(null)
    api.get(url, { signal }).then(next => {
      if (!signal.aborted) setData(next)
    }).catch(error => {
      if (!signal.aborted) setNotice({ text: error.message, error: true })
    })
    return () => { request.abort(); loadingPage.current?.abort() }
  }, [url])

  const more = async () => {
    if (!data?.next_cursor || loadingMore) return
    const request = new AbortController()
    loadingPage.current = request
    const { signal } = request
    setLoadingMore(true)
    setMoreError(null)
    try {
      const next = await api.get(url + '&after_at=' + encodeURIComponent(data.next_cursor.at)
        + '&after_id=' + data.next_cursor.id, { signal })
      if (!signal.aborted) setData(previous => previous === data
        ? { ...previous, next_cursor: next.next_cursor, entries: [...previous.entries, ...next.entries] } : previous)
    } catch (error) {
      if (!signal.aborted) setMoreError(error.message)
    } finally {
      if (!signal.aborted) setLoadingMore(false)
    }
  }
  const canContinue = () => !report.current || report.current.getBoundingClientRect().top >= window.innerHeight
  const moreButton = data?.next_cursor && <MoreRows cursor={data.next_cursor.id}
    pending={loadingMore} error={moreError} onLoad={more} canAdvance={canContinue}>
    加载更多记录（{data.entries.length} / {data.overview.entries}）
  </MoreRows>
  const canJump = view !== 'day' && data?.overview.entries > 10
  const jump = section => {
    if (!section.current) return
    loadingPage.current?.abort()
    setLoadingMore(false)
    section.current.focus({ preventScroll: true })
    section.current.scrollIntoView({ block: 'start' })
  }

  const go = (nextView, nextAnchor) => {
    if (!nextAnchor || (nextView === view && nextAnchor === anchor)) return
    if (canLeave.current && !canLeave.current()) return
    setData(null)
    setView(nextView)
    setAnchor(nextAnchor)
  }
  const shift = dir => go(view, dir < 0 ? data.prev : data.next)

  return (
    <Page title="时间轴" desc="按日、周、月、年回看记录，并生成可编辑的周期报告。">
      <div className="toolbar">
        <Segmented label="时间粒度" options={VIEWS} value={view}
          onChange={next => go(next, localDate())} />
        <DateInput aria-label="跳转到日期" value={anchor} onChange={e => go(view, e.target.value)} />
        <div className="pager">
          <button type="button" className="icon-button" aria-label="上一期" disabled={!data} onClick={() => shift(-1)}>
            <Icon name="chevronLeft" />
          </button>
          <span className="pager-range">{data ? formatRange(data.range[0], data.range[1]) : ''}</span>
          <button type="button" className="icon-button" aria-label="下一期" disabled={!data} onClick={() => shift(1)}>
            <Icon name="chevronRight" />
          </button>
        </div>
      </div>

      <Notice notice={notice} />

      {!data ? (!notice && <Loading label="正在加载时间轴…" />) : (<>
        <section ref={overview} tabIndex={-1} className="card summary" aria-label="本期概览">
          <div className="summary-main">
            <h2 className="summary-title">{data.period_label}</h2>
            {data.can_review_week && <Link className="inline-link" to={'/stats?view=week&week=' + data.range[0]}>核对这周的成果和投入 →</Link>}
            <p className="muted">这一{VIEWS.find(([k]) => k === view)[1]}你共留下 {data.overview.entries} 条记录</p>
            {canJump && <button type="button" className="text-button" onClick={() => jump(report)}>
              跳到{view === 'week' ? '周报' : view === 'month' ? '月报' : '年报'} ↓
            </button>}
          </div>
          <div className="stat-grid">
            <Stat label="记录" value={data.overview.entries} />
            <Stat label="覆盖分类" value={data.overview.categories} />
            <Stat label="平均心情" value={data.overview.mood?.toFixed(1) ?? '—'} />
          </div>
        </section>

        <div className="tl-strip" role="group" aria-label="切换周期">
          {data.periods.map((p) => (
            <button type="button" key={p.key}
              className={`tl-chip ${p.current ? 'current' : ''} ${p.count === 0 ? 'has-none' : ''}`}
              aria-pressed={p.current} title={p.count > 0 ? `${p.count} 条记录` : '无记录'}
              onClick={() => go(view, jumpAnchor(p.key, view))}>
              <span className="tl-chip-count">{p.count}</span>
              {p.label}
            </button>
          ))}
        </div>

        {view === 'day' && (
          <div className="card report">
            <div className="report-head">
              <div className="t"><Icon name="moon" size={15} />每日小结 · {data.period_label}</div>
              {data.summary && <AiFlag source={data.summary.source} />}
            </div>
            <div className="report-body">
              {data.summary
                ? <Markdown content={summaryBody(data.summary.content_md)} />
                : <p className="muted">这一天没有小结。每天 01:00 会自动生成前一日的小结，也可以在「今日」页手动生成。</p>}
            </div>
          </div>
        )}

        {view === 'day' ? (
          <>
            <div className="card">
              <Disclosure className="card-head" open={!collapsed.todos} onToggle={() => toggleSection('todos')} icon="check">
                <b>待办（{data.todos.length}）</b>
              </Disclosure>
              {!collapsed.todos && (
                <div className="tl-list">
                  {data.todos.map((t) => (
                    <div className="tl-item" key={t.id}>
                      <div className={`tl-dot ${t.status === 'done' ? 'done' : ''}`}>
                        {t.status === 'done' && <Icon name="check" size={11} />}
                      </div>
                      <div className={`tl-title ${t.status === 'done' ? 'done' : ''}`}>
                        <Link className="inline-link" to={'/agenda?action=' + t.id}>{t.title}</Link>
                        {t.status === 'debt' && <span className="badge red">待决定</span>}
                        {t.reserved && <span className="badge primary">预留 {t.minutes} 分钟</span>}
                        {t.status === 'waiting' && <span className="badge">等待中</span>}
                        {t.status === 'given_up' && <span className="badge">已放弃</span>}
                      </div>
                    </div>
                  ))}
                  {data.todos.length === 0 && <p className="muted">当天没有待办</p>}
                </div>
              )}
            </div>
            <div className="card">
              <Disclosure className="card-head" open={!collapsed.entries} onToggle={() => toggleSection('entries')} icon="records">
                <b>记录（{data.overview.entries}）</b>
              </Disclosure>
              {!collapsed.entries && (
                <div className="tl-list">
                  {data.entries.map((e) => <EntryItem key={e.id} entry={e} showCats={false} />)}
                  {moreButton}
                  {data.entries.length === 0 && <p className="muted">当天没有记录</p>}
                </div>
              )}
            </div>
          </>
        ) : (
          <div className="card">
            <div className="tl-list">
              {groupEntries(data.entries).map((group) => (
                <div key={group.day} className="tl-group">
                  <div className="tl-group-day">{formatDateCN(group.day)}</div>
                  {group.items.map((e) => <EntryItem key={e.id} entry={e} showCats />)}
                </div>
              ))}
              {moreButton}
              {data.entries.length === 0 && (
                <EmptyState title="这段时期还没有记录"><Link to="/records">去「记录」写下第一条 →</Link></EmptyState>
              )}
            </div>
          </div>
        )}

        {view !== 'day' && <PeriodReport key={view + data.period_key} data={data} canLeave={canLeave}
          sectionRef={report} back={canJump ? () => jump(overview) : null} />}
      </>)}
    </Page>
  )
}

// 周/月/年视图：同一天的记录归到一组，日期标题和时间轴的周期标题同一写法。
function groupEntries(entries) {
  const grouped = []
  for (const entry of entries) {
    const day = entry.created_at.slice(0, 10)
    const last = grouped[grouped.length - 1]
    if (last && last.day === day) last.items.push(entry)
    else grouped.push({ day, items: [entry] })
  }
  return grouped
}
