import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import ActualTime from './ActualTime.jsx'
import { Stat } from './Stat.jsx'
import { Loading } from './Feedback.jsx'

const signed = n => (n > 0 ? '+' : '') + n
const reasons = { missing: '缺少期初快照', changed: '目标口径有变', weekly: '按本周打卡计算' }

function Guidance({ totals, schedule, goals }) {
  const behind = goals.filter(g => g.status === 'active' && g.gap < 0).sort((a, b) => a.gap - b.gap)[0]
  if (behind) return <p>「{behind.title}」比预期落后 {Math.abs(behind.gap)} 个百分点。
    {behind.done ? '复查已完成的步骤是否推进了目标。' : '可以先安排一个能在今天完成的小步骤。'}
    <Link className="inline-link" to={'/goals?review=' + behind.id}>查看复盘 →</Link></p>
  if (totals.paired >= 3 && totals.bias >= 20) return <p>
    {totals.paired} 项可比待办合计超时 {totals.measured - totals.estimated} 分钟。下次排程时，给同类任务多留一些时间。</p>
  if (schedule.unfinished) return <p>原计划中还有 {schedule.unfinished} 项未完成。先处理其中最重要的一项，再增加新任务。
    <Link className="inline-link" to="/">查看今日 →</Link></p>
  if (totals.done > totals.recorded) return <p>还有 {totals.done - totals.recorded} 项未记录用时，可在下方完成明细中补录。</p>
  return null
}

function Allocation({ data }) {
  const [expanded, setExpanded] = useState(false)
  if (!data.goals.length) return null
  const visible = expanded ? data.goals : data.goals.slice(0, 5)
  return <div className="execution-block">
    <h3>时间去向与目标进展</h3>
    <p className="muted">条形长度表示已记录用时占比。进度与 {data.baseline} 当天的快照比较。</p>
    {visible.map(g => <div key={g.id ?? 'none'} className="allocation-line">
      <div className="section-heading">
        {g.id ? <Link className="inline-link" to={'/goals?review=' + g.id}>{g.title}</Link> : <strong>{g.title}</strong>}
        <span>{g.minutes == null ? '—' : g.minutes + ' 分钟'} · 已记 {g.recorded}/{g.done} 项</span>
      </div>
      <progress value={g.minutes ?? 0} max={data.totals.minutes ?? 1} aria-label={g.title + '用时占比'} />
      {g.id && <small className="muted">
        {g.reason === 'weekly' ? '本周' : '当前'}进度 {g.progress}% · {g.reason ? reasons[g.reason] : '进度变化 ' + signed(g.change) + ' 个百分点'}
        {g.gap != null && ' · 与预期相差 ' + signed(g.gap) + ' 个百分点'}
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
  const [days, setDays] = useState(30)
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
        <p className="muted">{data.since} 至 {data.today} · 实际投入按当天记录累计，包含未完成的待办。其余完成数据按完成日统计，未记用时留空。</p>
        <div className="stat-grid">
          <Stat label="实际投入" value={data.effort_minutes ?? '—'} unit="分钟" />
          <Stat label="已记用时 / 已完成" value={t.recorded} total={t.done} unit="项" />
          <Stat label="用时偏差" value={t.bias == null ? '—' : signed(t.bias) + '%'} />
          <Stat label="按期完成率" value={s.due ? Math.round(1000 * s.on_time / s.due) / 10 + '%' : '—'} />
        </div>
        <div className="panel-soft execution-note">
          <p>{t.paired ? t.paired + ' 项可比待办，首次预计 ' + t.estimated + ' 分钟，实际 ' + t.measured + ' 分钟。'
            : '同时有首次预计用时和实际用时的待办，才计算用时偏差。'}</p>
          <p>{s.due ? '首次计划在本期且已过期的 ' + s.due + ' 项中，按期 ' + s.on_time + '，逾期完成 ' + s.late +
            '，未完成 ' + s.unfinished + '，放弃 ' + s.given_up + (s.unknown ? '，完成日期未知 ' + s.unknown : '') + '。'
            : '本期暂无可评估的到期计划。'}不含今天到期或缺少首次计划日期的待办。</p>
          <Guidance {...data} />
        </div>
        {t.done > 0 ? <details className="execution-log">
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
        </details> : <p>这段时间还没有完成的待办。完成后可在「今日」选择「记用时」。</p>}
        <Allocation data={data} />
        <Habits habits={data.habits} />
      </>}
  </section>
}
