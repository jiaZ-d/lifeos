import React, { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { gapText } from '../lib/format.js'
import { useViewChoice } from '../lib/usePagePosition.js'
import { api } from '../api.js'
import ActualTime from './ActualTime.jsx'
import { Stat } from './Stat.jsx'
import { Loading } from './Feedback.jsx'

const signed = n => (n > 0 ? '+' : '') + n
const reasons = { missing: '缺少期初快照', changed: '目标口径有变', weekly: '按本周打卡计算' }

function Guidance({ totals, schedule, goals, showLog }) {
  const behind = goals.reduce((worst, g) => g.status === 'active' && g.gap < (worst?.gap ?? 0) ? g : worst, null)
  let message
  if (behind) {
    message = <>
      <strong>{behind.title} · {gapText(behind.gap)}</strong>
      <p>{behind.reason === 'weekly' ? '按本周打卡天数' : '按当前目标期限'}计算，进度 {behind.progress}%。
        {behind.done ? '检查已完成的步骤是否推进了目标。' : '先安排今天能完成的一步。'}
        <Link id="priority-review" className="inline-link" to={'/goals?review=' + behind.id}>查看复盘 →</Link>
      </p>
    </>
  } else if (totals.paired >= 3 && totals.bias >= 20) {
    message = <><strong>{totals.paired} 项待办合计超时 {totals.measured - totals.estimated} 分钟</strong>
      <p>下次安排同类任务时多留一些时间。<Link className="inline-link" to="/agenda">查看安排 →</Link></p></>
  } else if (schedule.unfinished) {
    message = <><strong>原计划还有 {schedule.unfinished} 项未完成</strong>
      <p>先选最重要的一项，确认如何继续。<Link className="inline-link" to="/agenda?scope=open">查看未完成 →</Link></p></>
  } else if (totals.done > totals.recorded) {
    message = <><strong>还有 {totals.done - totals.recorded} 项未记录用时</strong>
      <p>补上实际用时后可核对估时。<button className="text-button" onClick={showLog}>去补录 →</button></p></>
  } else if (!totals.done) {
    message = <p>这段时间还没有完成的待办。<Link className="inline-link" to="/">安排今天的一步 →</Link></p>
  } else if (!totals.paired) {
    message = <p>还没有同时记录预计和实际用时的待办，暂时无法比较估时。</p>
  }
  return message ? <div className="panel-soft execution-note">{message}</div> : null
}

function Allocation({ data }) {
  const [expanded, setExpanded] = useState(false)
  if (!data.goals.length) return null
  const visible = expanded ? data.goals : data.goals.slice(0, 5)
  return <div className="execution-block">
    <h3>时间去向与目标进展</h3>
    <p className="muted">{data.totals.minutes > 0 ? '条形长度表示已记录用时占比。' : '暂无用时可比较。'}
      进度与 {data.baseline} 当天的快照比较。</p>
    {visible.map(g => <div key={g.id ?? 'none'} className="allocation-line">
      <div className="section-heading">
        {g.id ? <Link className="inline-link" to={'/goals?review=' + g.id}>{g.title}</Link> : <strong>{g.title}</strong>}
        <span>{g.minutes == null ? '—' : g.minutes + ' 分钟'} · 已记 {g.recorded}/{g.done} 项</span>
      </div>
      {g.minutes != null && data.totals.minutes > 0 &&
        <progress value={g.minutes} max={data.totals.minutes} aria-label={g.title + '用时占比'} />}
      {g.id && <small className="muted">
        {g.reason === 'weekly' ? '本周' : '当前'}进度 {g.progress}% · {g.reason ? reasons[g.reason] : '进度变化 ' + signed(g.change) + ' 个百分点'}
        {g.gap != null && ' · ' + gapText(g.gap)}
      </small>}
    </div>)}
    {data.goals.length > 5 && <button type="button" className="text-button" aria-expanded={expanded}
      onClick={() => setExpanded(!expanded)}>{expanded ? '收起' : '查看全部 ' + data.goals.length + ' 组'}</button>}
  </div>
}

function Habits({ habits }) {
  if (!habits.length) return null
  return <div className="execution-block">
    <h3>习惯变化 · 最近 8 个完整周</h3>
    <p className="muted">{habits[0].start} 至 {habits[0].end}，从左到右按周显示打卡天数。同日只计一次，短横线表示未满一周。</p>
    {habits.map(h => <div key={h.id} className="allocation-line">
      <div className="section-heading"><strong>{h.title}</strong>
        <small>{h.change == null ? '满 8 周后比较' : '后四周比前四周平均每周 ' + signed(h.change) + ' 天'}</small>
      </div>
      <div className="habit-weeks">{h.weeks.map((count, i) =>
        <span key={i} aria-label={'第 ' + (i + 1) + ' 周' + (count == null ? '不足一周' : count + ' 天')}
          style={{ '--days': ((count ?? 0) / 7 * 100) + '%' }}>{count ?? '—'}</span>)}</div>
    </div>)}
  </div>
}

export default function ExecutionReview({ onTimeChange, revision }) {
  const [days, setDays] = useViewChoice('days', 30)
  const [page, setPage] = useState(1)
  const [refresh, setRefresh] = useState(0)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const retry = () => setRefresh(n => n + 1)
  useEffect(() => {
    let active = true
    setError('')
    api.get('/api/stats/execution?days=' + days + '&page=' + page)
      .then(result => { if (active) setData(result) })
      .catch(err => { if (active) setError(err.message) })
    return () => { active = false }
  }, [days, page, refresh, revision])
  const log = useRef(null)
  const showLog = () => {
    if (!log.current) return
    log.current.open = true
    log.current.querySelector('summary').focus({ preventScroll: true })
    log.current.scrollIntoView({ block: 'center' })
  }
  const t = data?.totals
  const s = data?.schedule
  return <section className="card execution" aria-label="执行分析">
    <div className="section-heading">
      <h2>执行分析</h2>
      <div className="segmented" aria-label="分析周期" role="group">
        {[7, 30, 90].map(n => <button key={n} type="button" className={days === n ? 'active' : ''}
          aria-pressed={days === n} onClick={() => {
            if (n !== days) { setData(null); setPage(1); setDays(n) }
          }}>近 {n} 天</button>)}
      </div>
    </div>
    {error ? <div className="notice error" role="alert">执行分析加载失败，{error}
      <button type="button" className="text-button" onClick={retry}>重试</button></div>
      : !data ? <Loading label="正在分析执行情况…" /> : <>
        <p className="muted execution-range">{data.since} 至 {data.today}</p>
        <div className="execution-pair">
          <div className="execution-summary">
            <Guidance {...data} showLog={showLog} />
            <div className="stat-grid">
              <Stat label="实际投入" value={data.effort_minutes ?? '—'} unit="分钟" />
              <Stat label="已记用时 / 已完成" value={t.recorded} total={t.done} unit="项" />
              <Stat label="用时偏差" value={t.bias == null ? '—' : signed(t.bias) + '%'} />
              <Stat label="按期完成率" value={s.due ? Math.round(1000 * s.on_time / s.due) / 10 + '%' : '—'} />
            </div>
            <details className="execution-method">
              <summary>计算方式与数据范围</summary>
              <p>实际投入按记录日期累计，包含未完成的待办。其余完成数据按完成日统计。未记录或无法比较时显示「—」。</p>
              <p>{t.paired ? t.paired + ' 项可比待办，首次预计 ' + t.estimated + ' 分钟，实际 ' + t.measured + ' 分钟。'
                : '同时有首次预计用时和实际用时的待办，才计算用时偏差。'}</p>
              <p>{s.due ? '首次计划在本期且已过期的 ' + s.due + ' 项中，按期 ' + s.on_time + '，逾期完成 ' + s.late +
                '，未完成 ' + s.unfinished + '，放弃 ' + s.given_up + (s.unknown ? '，完成日期未知 ' + s.unknown : '') + '。'
                : '本期暂无可评估的到期计划。'}不含今天到期或缺少首次计划日期的待办。</p>
            </details>
            {t.done > 0 && <details ref={log} className="execution-log">
              <summary>完成明细与用时补录（{t.done} 项）</summary>
              {data.items.map(item => <div key={item.id} className="row">
                <div className="grow">{item.title}<br /><small className="muted">{item.done_at.slice(0, 10)}
                  {item.original_minutes > 0 && ' · 首次预计 ' + item.original_minutes + ' 分钟'}</small></div>
                <ActualTime action={item} onSaved={onTimeChange} />
              </div>)}
              {data.pages > 1 && <div className="row">
                <button className="ghost" disabled={data.page <= 1} onClick={() => setPage(data.page - 1)}>上一页</button>
                {data.page} / {data.pages}
                <button className="ghost" disabled={data.page >= data.pages} onClick={() => setPage(data.page + 1)}>下一页</button>
              </div>}
            </details>}
          </div>
          <Allocation data={data} />
        </div>
        <Habits habits={data.habits} />
      </>}
  </section>
}
