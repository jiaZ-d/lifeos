import React, { useEffect, useRef, useState } from 'react'
import './Stats.css'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api.js'
import { Page } from '../components/Page.jsx'
import LongTermReview from '../components/LongTermReview.jsx'
import FourWeeks from '../components/FourWeeks.jsx'
import WeekResults from '../components/WeekResults.jsx'
import ReviewImpact from '../components/ReviewImpact.jsx'
import ExecutionReview from '../components/ExecutionReview.jsx'
import { Stat } from '../components/Stat.jsx'
import { EmptyState, Loading, Notice } from '../components/Feedback.jsx'
import { chartColors, useChart } from '../lib/chart.js'

const axisText = () => ({ color: chartColors().text, fontSize: 11 })

function Heatmap({ data }) {
  const ref = useRef(null)
  useChart(ref, () => {
    const colors = chartColors()
    const year = data.year
    // 正方形格子：按容器宽度算边长（约 53 周 + 标签）
    const width = ref.current.clientWidth || 900
    const cell = Math.max(9, Math.min(17, Math.floor((width - 78) / 54)))
    // 空白日期也要有格子（最浅色），否则大半年看起来是空的
    const two = (n) => String(n).padStart(2, '0')
    const days = []
    for (let d = new Date(year, 0, 1); d.getFullYear() === year; d.setDate(d.getDate() + 1)) {
      days.push([`${year}-${two(d.getMonth() + 1)}-${two(d.getDate())}`, 0])
    }
    return {
      tooltip: { formatter: (p) => `${p.value[0]}：完成 ${p.value[1]} 项` },
      visualMap: { min: 0, max: 6, show: false, inRange: { color: colors.greens } },
      calendar: {
        range: [`${year}-01-01`, `${year}-12-31`],
        cellSize: [cell, cell],
        itemStyle: { color: colors.card, borderColor: 'transparent', borderWidth: 2 },
        splitLine: { show: false },
        left: 46, right: 16, top: 24, bottom: 8,
        dayLabel: { firstDay: 1, nameMap: ['日', '一', '二', '三', '四', '五', '六'], ...axisText() },
        monthLabel: { nameMap: ['1月', '2月', '3月', '4月', '5月', '6月', '7月', '8月', '9月', '10月', '11月', '12月'], ...axisText() },
        yearLabel: { show: false },
      },
      series: [{ type: 'heatmap', coordinateSystem: 'calendar', data: days.map(([day]) => [day, data.actions[day] || 0]) }],
    }
  }, [data])
  return (
    <div className="heatmap-scroll" role="region" aria-label="全年热力图，可横向滚动" tabIndex={0}>
      <div ref={ref} className="chart" style={{ height: 190 }} />
    </div>
  )
}

function Trend({ trend }) {
  const ref = useRef(null)
  useChart(ref, () => {
    const colors = chartColors()
    return {
      tooltip: { trigger: 'axis' },
      legend: { data: ['完成', '计划'], top: 0, right: 8, textStyle: { color: colors.text, fontSize: 12 } },
      grid: { top: 34, left: 36, right: 16, bottom: 28 },
      xAxis: { type: 'category', data: trend.series.map((x) => x.date.slice(5)), axisLine: { lineStyle: { color: colors.axis } }, axisLabel: axisText() },
      yAxis: { type: 'value', minInterval: 1, axisLine: { show: false }, axisLabel: axisText(), splitLine: { lineStyle: { color: colors.grid } } },
      series: [
        { name: '完成', type: 'bar', data: trend.series.map((x) => x.done), itemStyle: { color: colors.primary, borderRadius: [3, 3, 0, 0] }, barMaxWidth: 14 },
        { name: '计划', type: 'line', data: trend.series.map((x) => x.planned), smooth: true, itemStyle: { color: colors.muted }, lineStyle: { color: colors.muted }, symbolSize: 5 },
      ],
    }
  }, [trend])
  return <div ref={ref} className="chart" style={{ height: 300 }} />
}

export default function Stats() {
  const [params] = useSearchParams()
  if (params.get('view') === 'long') return <Page title="月季回顾" desc="对照各期的目标进展和时间投入，选择今天能推进的一步。"
    actions={<Link className="inline-link" to="/stats">返回统计 →</Link>}>
    <LongTermReview />
  </Page>
  if (params.get('view') === 'week') return <Weekly week={params.get('week')} current={params.get('current') === '1'} />
  return <Overview week={params.get('week')} current={params.get('current') === '1'} />
}

function Weekly({ current, week }) {
  const [revision, setRevision] = useState(0)
  return <Page title="周回顾" desc="核对成果、投入和改期，再安排下一周。"
    actions={<Link className="inline-link" to="/stats">查看完整统计 →</Link>}>
    <WeekResults key={week || String(current)} week={week} current={current}
      revision={revision} onTimeChange={() => setRevision(n => n + 1)} />
    <FourWeeks revision={revision} />
  </Page>
}

function Overview({ current, week }) {
  const [revision, setRevision] = useState(0)
  const [data, setData] = useState({ heatmap: null, trend: null, proc: null })
  const [loading, setLoading] = useState(true)
  const [notice, setNotice] = useState(null) // { text, error? }

  const load = async () => {
    setNotice(null)
    setLoading(true)
    const [heatmap, trend, proc] = await Promise.allSettled([
      api.get('/api/stats/heatmap'), api.get('/api/stats/trend'), api.get('/api/stats/procrastination'),
    ])
    // 单个接口失败不影响其余卡片，但要说明哪一部分没加载出来
    const failed = [heatmap, trend, proc].filter((item) => item.status === 'rejected')
    setData({
      heatmap: heatmap.value ?? null,
      trend: trend.value ?? null,
      proc: proc.value ?? null,
    })
    if (failed.length === 3) setNotice({ text: `统计数据加载失败：${failed[0].reason?.message || '请稍后重试'}`, error: true })
    else if (failed.length) setNotice({ text: '部分统计数据没有加载出来，可刷新重试。', error: true })
    setLoading(false)
  }
  useEffect(() => { load() }, [])

  const refresh = () => setRevision(n => n + 1)
  const weekly = <WeekResults key={week || String(current)} week={week} current={current} revision={revision} onTimeChange={refresh} />
  const sum = data.trend?.summary
  const proc = data.proc
  const none = !data.heatmap && !data.trend && !data.proc

  return (
    <Page title="统计" desc="对照时间投入和目标进展，调整接下来的计划。"
      actions={<>
        <Link className="btn ghost" to="/stats?view=week&current=1">本周回顾</Link>
        <Link className="btn ghost" to="/stats?view=long">月季回顾</Link>
      </>}>
      <ExecutionReview revision={revision} onTimeChange={refresh} />
      {weekly}
      <ReviewImpact revision={revision} />
      <Notice notice={notice} />
      {loading && <Loading label="正在加载统计…" />}
      {!loading && none && <div className="card">
        <EmptyState title="暂时没有统计数据" action={<button type="button" className="ghost" onClick={load}>重新加载</button>} />
      </div>}

      {data.heatmap && <section className="card">
        <div className="section-heading"><h2>{data.heatmap.year} 年待办完成热力图</h2></div>
        <Heatmap data={data.heatmap} />
      </section>}

      {data.trend && <section className="card">
        <div className="section-heading"><h2>近 30 天待办完成情况</h2></div>
        {sum && <div className="stat-grid">
          <Stat label="完成" value={sum.done} unit="项" />
          <Stat label="计划" value={sum.planned} unit="项" />
          <Stat label="完成率" value={sum.rate != null ? `${Math.round(sum.rate * 100)}%` : '—'} />
        </div>}
        <Trend trend={data.trend} />
      </section>}

      {proc && <section className="card">
        <div className="section-heading"><h2>待办健康度</h2></div>
        <div className="stat-grid">
          <Stat label="待处理欠账" value={proc.debt} unit="条" />
          <Stat label="已放弃" value={proc.given_up} unit="条" />
          <Stat label="平均顺延" value={proc.avg_postpone_count} unit="次" />
        </div>
      </section>}

      {!loading && !none && <p className="muted toolbar-hint">
        周报、月报和年报在「<Link to="/timeline" className="inline-link">时间轴</Link>」生成，生成后可编辑保存。
      </p>}
    </Page>
  )
}
