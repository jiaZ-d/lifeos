import React, { memo, useContext, useLayoutEffect, useRef, useState } from 'react'
import MoreRows from '../components/MoreRows.jsx'
import PeriodReport from '../components/PeriodReport.jsx'
import DateInput from '../components/DateInput.jsx'
import { Link, useSearchParams } from 'react-router-dom'
import { PageHistory, useViewChoice } from '../lib/usePagePosition.js'
import { useTimeline, rowId } from '../lib/useTimeline.js'
import './Timeline.css'
import { Page } from '../components/Page.jsx'
import { Icon } from '../components/Icon.jsx'
import { Markdown } from '../components/Markdown.jsx'
import { Stat } from '../components/Stat.jsx'
import { Segmented } from '../components/Segmented.jsx'
import { Disclosure } from '../components/Disclosure.jsx'
import { EmptyState, Loading, Notice } from '../components/Feedback.jsx'
import { CATEGORY_CN, formatDateCN, formatRange, localDate, summaryBody, summarySchedule } from '../lib/format.js'

const VIEWS = [['day', '日'], ['week', '周'], ['month', '月'], ['year', '年']]

function AiFlag({ source }) {
  const label = { ai: 'AI 生成', local: '本地生成', edited: '已编辑' }[source] || '历史版本'
  return <span className={`ai-flag ${source === 'ai' ? 'ai' : 'edited'}`}>{label}</span>
}

const EntryItem = memo(function EntryItem({ entry }) {
  const info = entry.is_private ? null : [
    (entry.categories || []).map(c => CATEGORY_CN[c] || c).join('、'),
    entry.mood != null && `心情 ${entry.mood}/5`,
  ].filter(Boolean).join(' · ')
  return (
    <Link className={`tl-item tl-original cat-${entry.primary_category}`}
      id={rowId(entry)} data-return-anchor
      to={`/records?entry=${entry.id}&at=${entry.created_at}`} state={{ from: 'timeline' }}>
      <time dateTime={entry.created_at}>{entry.created_at.slice(11, 16)}</time>
      {entry.is_private
        ? <span className="tl-title tl-lock"><Icon name="lock" size={13} />私密记录 · 解锁后可见</span>
        : <span className="tl-title">{entry.title || '（无标题）'}</span>}
      {info && <span className="tl-meta">{info}</span>}
    </Link>
  )
})

function savedPosition(history) {
  const match = /^tl-entry-(\d+)@(.+)$/.exec(history?.focusId)
  return match ? { id: Number(match[1]), at: match[2] } : null
}

export default function Timeline() {
  const [params] = useSearchParams()
  const week = params.get('week')
  const start = /^\d{4}-\d{2}-\d{2}$/.test(week) && week >= '0001-01-01' && week <= '9998-12-31'
    && Number.isFinite(Date.parse(week)) && new Date(week).toISOString().startsWith(week) ? week : null
  const [view, setView] = useViewChoice('view', start ? 'week' : 'day')
  const [anchor, setAnchor] = useViewChoice('date', start || localDate)
  const history = useContext(PageHistory)
  const [position, setPosition] = useState(() => savedPosition(history))
  const { data, failure, retry, pending, error, read, cancelPage } = useTimeline(view, anchor, position)
  const overview = useRef(null)
  const dates = useRef(null)
  const report = useRef(null)
  const canLeave = useRef(null)
  const today = localDate()
  const [collapsed, setCollapsed] = useViewChoice('collapsed', { todos: false, entries: false })
  const toggleSection = (k) => setCollapsed((c) => ({ ...c, [k]: !c[k] }))

  // Do not scroll the whole page or reset a manual swipe when more rows load.
  useLayoutEffect(() => {
    const strip = dates.current
    const current = strip?.querySelector('[aria-pressed="true"]')
    if (!current) return
    const center = () => {
      if (strip.scrollWidth <= strip.clientWidth) return
      const item = current.getBoundingClientRect()
      strip.scrollLeft += item.left - strip.getBoundingClientRect().left - (strip.clientWidth - item.width) / 2
    }
    center()
    const resize = new ResizeObserver(center)
    resize.observe(strip)
    return () => resize.disconnect()
  }, [data?.periods])

  // A resize or text zoom can move the pager into view while the reader
  // is checking the sample or editing a report. Do not shift that report.
  const canContinue = () => !report.current || (
    !report.current.dataset.reviewing && !report.current.contains(document.activeElement) &&
    report.current.getBoundingClientRect().top >= window.innerHeight
  )
  const moreButton = data?.next_cursor && <MoreRows cursor={data.next_cursor.id}
    pending={!!pending} error={error?.kind === 'after' ? error.message : null} onLoad={() => read('after')}
    canAdvance={canContinue}>加载更多记录（{data.entries.length} / {data.overview.entries}）</MoreRows>
  const earlier = data?.previous_cursor && <div className="more-rows">
    {error?.kind === 'before' && <span role="alert">{error.message}</span>}
    <button type="button" className="ghost" disabled={!!pending} onClick={() => read('before')}>
      {pending === 'before' ? '正在加载…' : error?.kind === 'before' ? '重试' : '加载更早记录'}
    </button>
  </div>
  const canJump = view !== 'day' && data?.overview.entries > 10
  const jump = section => {
    if (!section.current) return
    cancelPage()
    section.current.focus({ preventScroll: true })
    section.current.scrollIntoView({ block: 'start' })
  }

  const go = (nextView, nextAnchor) => {
    if (!nextAnchor || (nextView === view && nextAnchor === anchor)) return
    if (canLeave.current && !canLeave.current()) return
    setPosition(null)
    setView(nextView)
    setAnchor(nextAnchor)
  }
  const edges = data?.overview.entries > 50 && (
    <div className="tl-edges" role="group" aria-label="快速定位记录">
      <button type="button" className="text-button" disabled={!!pending} onClick={() => read('first')}>跳到最早</button>
      <button type="button" className="text-button" disabled={!!pending} onClick={() => read('last')}>跳到最新</button>
      {(error?.kind === 'first' || error?.kind === 'last') && <span role="alert">{error.message}</span>}
    </div>
  )
  const list = data && (
    <>
      {data.missing && <div className="notice" role="status" tabIndex={-1} id={rowId(data.missing)}>
        原记录已不在本期，已重新读取附近的记录。
      </div>}
      {earlier}
      <div className="tl-list">
        {view === 'day'
          ? data.entries.map(entry => <EntryItem key={entry.id} entry={entry} />)
          : groupEntries(data.entries).map(group => (
            <div key={group.day} className="tl-group">
              <h3 className="tl-group-day">{formatDateCN(group.day)}</h3>
              {group.items.map(entry => <EntryItem key={entry.id} entry={entry} />)}
            </div>
          ))}
        {moreButton}
      </div>
      {!data.entries.length && <EmptyState title={view === 'day' ? '当天没有记录' : '这段时期还没有记录'}>
        <Link to="/records">去「记录」写下第一条 →</Link>
      </EmptyState>}
    </>
  )

  return (
    <Page title="时间轴" desc="回看原始记录，整理周报、月报和年报。">
      <div className="toolbar tl-toolbar">
        <div className="tl-scale">
          <Segmented label="时间粒度" options={VIEWS} value={view} onChange={next => go(next, anchor)} />
          <button type="button" className="text-button" disabled={anchor === today} onClick={() => go(view, today)}>
            {anchor === today ? '今天' : '回到今天'}
          </button>
        </div>
        <div className="pager">
          <button type="button" className="icon-button" aria-label="上一期" disabled={!data?.prev} onClick={() => go(view, data.prev)}>
            <Icon name="chevronLeft" />
          </button>
          <DateInput aria-label="跳转到日期" value={anchor} min="0001-01-01" max="9998-12-31"
            onChange={e => { if (e.target.validity.valid) go(view, e.target.value) }} />
          <button type="button" className="icon-button" aria-label="下一期" disabled={!data?.next} onClick={() => go(view, data.next)}>
            <Icon name="chevronRight" />
          </button>
        </div>
      </div>

      {failure && <Notice notice={{ text: failure, error: true }}>
        <button className="ghost" type="button" onClick={retry}>重试</button>
      </Notice>}

      {!data ? (!failure && <Loading label="正在加载时间轴…" />) : (<>
        <section ref={overview} tabIndex={-1} className="card summary tl-summary" aria-label="本期概览">
          <div className="summary-main">
            <h2 className="summary-title">{data.period_label}</h2>
            <p className="muted">{view === 'day' ? '这一天' : '本' + VIEWS.find(([k]) => k === view)[1]}共留下 {data.overview.entries} 条记录</p>
            {data.can_review_week && <Link className="inline-link" to={'/stats?view=week&week=' + data.range[0]}>核对这周的成果和投入 →</Link>}
          </div>
          <div className="stat-grid">
            {view === 'day' ? <Stat label="待办" value={data.todos.length} /> : <Stat label="可用于摘要" value={data.usable_entries} />}
            <Stat label="覆盖分类" value={data.overview.categories} />
            <Stat label="平均心情" value={data.overview.mood?.toFixed(1) ?? '—'} />
          </div>
          {canJump && <button type="button" className="ghost" onClick={() => jump(report)}>
            跳到{view === 'week' ? '周报' : view === 'month' ? '月报' : '年报'} ↓
          </button>}
        </section>

        <div className={view === 'year' ? 'tl-strip tl-strip-years' : 'tl-strip'} role="group" aria-label="切换周期" ref={dates}>
          {data.periods.map((p) => (
            <button type="button" key={p.key}
              className={`tl-chip ${p.current ? 'current' : ''} ${p.count === 0 ? 'has-none' : ''}`}
              aria-pressed={p.current} title={p.count > 0 ? `${p.count} 条记录` : '无记录'}
              onClick={() => go(view, p.anchor || p.key)}>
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
                : <p className="muted">这一天没有小结。{summarySchedule(data.summary_schedule)}</p>}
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
              {!collapsed.entries && <>{edges}{list}</>}
            </div>
          </>
        ) : (
          <section className="card tl-card" aria-label="本期记录">
            <div className="section-heading">
              <h2>{formatRange(...data.range)}</h2>
              {edges}
            </div>
            {list}
          </section>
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
