import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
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
const REPORT_VIEWS = { week: '周报', month: '月报', year: '年报' }
const NO_REPORT = { exists: false, content_md: '', ai_generated: true }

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
  const [view, setView] = useState('day')
  const [anchor, setAnchor] = useState(localDate)
  const [data, setData] = useState(null)
  const [report, setReport] = useState(NO_REPORT)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const [reportBusy, setReportBusy] = useState(false)
  const [notice, setNotice] = useState(null) // { text, error? }
  const [collapsed, setCollapsed] = useState({ todos: false, entries: false })
  const toggleSection = (k) => setCollapsed((c) => ({ ...c, [k]: !c[k] }))

  const canReport = view in REPORT_VIEWS

  const load = async () => {
    try {
      const d = await api.get(`/api/timeline?view=${view}&date=${anchor}`)
      setData(d)
      setReport(canReport
        ? await api.get(`/api/timeline/reports/${view}/${encodeURIComponent(d.period_key)}`)
        : NO_REPORT)
      setEditing(false)
      setNotice(null)
    } catch (error) {
      setNotice({ text: error.message, error: true })
    }
  }
  useEffect(() => { load() }, [view, anchor])

  const shift = (dir) => setAnchor(dir < 0 ? data.prev : data.next)

  const genReport = async () => {
    setReportBusy(true)
    setNotice(null)
    try {
      const r = await api.post('/api/timeline/reports/generate', { period_type: view, period_key: data.period_key })
      setReport({ exists: true, content_md: r.content_md, source: r.source })
      setNotice({ text: r.degraded ? 'AI 不可用，已根据记录生成本地摘要' : '已生成，可直接编辑' })
    } catch (error) {
      setNotice({ text: error.message, error: true })
    } finally {
      setReportBusy(false)
    }
  }

  const saveEdit = async () => {
    try {
      await api.put(`/api/timeline/reports/${view}/${encodeURIComponent(data.period_key)}`, { content_md: draft })
      setReport({ exists: true, content_md: draft, source: 'edited' })
      setEditing(false)
      setNotice({ text: '修改已保存' })
    } catch (error) {
      setNotice({ text: error.message, error: true })
    }
  }

  return (
    <Page title="时间轴" desc="按日、周、月、年回看记录，并生成可编辑的周期报告。">
      <div className="toolbar">
        <Segmented label="时间粒度" options={VIEWS} value={view}
          onChange={(next) => { setView(next); setAnchor(localDate()) }} />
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
        <section className="card summary" aria-label="本期概览">
          <div className="summary-main">
            <h2 className="summary-title">{data.period_label}</h2>
            <p className="muted">这一{VIEWS.find(([k]) => k === view)[1]}你共留下 {data.entries.length} 条记录</p>
          </div>
          <div className="stat-grid">
            <Stat label="记录" value={data.entries.length} />
            <Stat label="覆盖分类" value={new Set(data.entries.filter((e) => !e.is_private).map((e) => e.primary_category)).size} />
            <Stat label="平均心情" value={moodAverage(data.entries)} />
          </div>
        </section>

        <div className="tl-strip" role="group" aria-label="切换周期">
          {data.periods.map((p) => (
            <button type="button" key={p.key}
              className={`tl-chip ${p.current ? 'current' : ''} ${p.count === 0 ? 'has-none' : ''}`}
              aria-pressed={p.current} title={p.count > 0 ? `${p.count} 条记录` : '无记录'}
              onClick={() => setAnchor(jumpAnchor(p.key, view))}>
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
                        {t.title}{t.status === 'debt' && <span className="badge red">欠账</span>}
                      </div>
                    </div>
                  ))}
                  {data.todos.length === 0 && <p className="muted">当天没有待办</p>}
                </div>
              )}
            </div>
            <div className="card">
              <Disclosure className="card-head" open={!collapsed.entries} onToggle={() => toggleSection('entries')} icon="records">
                <b>记录（{data.entries.length}）</b>
              </Disclosure>
              {!collapsed.entries && (
                <div className="tl-list">
                  {data.entries.map((e) => <EntryItem key={e.id} entry={e} showCats={false} />)}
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
              {data.entries.length === 0 && (
                <EmptyState title="这段时期还没有记录"><Link to="/records">去「记录」写下第一条 →</Link></EmptyState>
              )}
            </div>
          </div>
        )}

        {canReport && (
          <div className="card report">
            <div className="report-head">
              <div className="t">
                <Icon name="timeline" size={15} />{REPORT_VIEWS[view]} · {data.period_label}
                {report.exists && <AiFlag source={report.source} />}
              </div>
              {!editing && <div className="row">
                <button type="button" className="ghost" disabled={reportBusy} onClick={genReport}>
                  <Icon name="sparkle" />{reportBusy ? '生成中…' : report.exists ? '重新生成' : 'AI 生成'}
                </button>
                {report.exists && <button type="button" className="ghost"
                  onClick={() => { setDraft(report.content_md); setEditing(true) }}>
                  <Icon name="edit" />编辑
                </button>}
              </div>}
            </div>
            {view === 'week' && <Link to="/goals">查看最近 7 天目标变化与采纳结果 →</Link>}
            {editing ? (
              <div className="report-body">
                <div className="edit-bar">
                  <span className="muted">保存后标记为「已编辑」，重新生成会覆盖</span>
                  <div className="row">
                    <button type="button" className="ghost" onClick={() => setEditing(false)}>取消</button>
                    <button type="button" onClick={saveEdit}>保存修改</button>
                  </div>
                </div>
                <textarea className="report-editor" value={draft} onChange={(e) => setDraft(e.target.value)} />
              </div>
            ) : (
              <div className="report-body">
                {report.exists
                  ? <Markdown content={report.content_md} />
                  : <p className="muted">还没有{REPORT_VIEWS[view]}。点右上角「AI 生成」，基于这段时间的记录自动撰写，生成后可自由编辑。</p>}
              </div>
            )}
          </div>
        )}
      </>)}
    </Page>
  )
}

function moodAverage(entries) {
  const moods = entries.filter((e) => e.mood).map((e) => e.mood)
  return moods.length ? (moods.reduce((sum, mood) => sum + mood, 0) / moods.length).toFixed(1) : '—'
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
