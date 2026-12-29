import React from 'react'
import { Link } from 'react-router-dom'

function original(row) {
  return '/records?entry=' + row.id + '&at=' + encodeURIComponent(row.created_at)
}

export function ReviewEvidence({ data }) {
  const evidence = data.evidence
  if (!evidence) return null
  const { facts, examples } = evidence
  const { goal } = data
  return <details className="review-proof">
    <summary>查看复盘依据</summary>
    <div className="form-stack">
      <p>{goal.tracking === 'numeric' ? '按累计值 ' + goal.current_value + ' / ' + goal.target + (goal.unit || '') + ' 计算。'
        : goal.tracking === 'habit' ? '本周已打卡 ' + goal.current_value + ' 天，目标 ' + goal.target + ' 天。'
        : goal.task_count ? '按子目标的平均完成进度计算。直接关联目标的待办只计入投入。'
        : '直接关联的待办已完成 ' + goal.direct_done + ' / ' + goal.direct_total + ' 项。'}
        {goal.tracking === 'habit' ? '每周一重新计数，预计进度按本周已过天数计算。'
          : goal.expected != null && '预计进度按创建日到截止日的时间比例计算。'}
        {facts.comparison_gap ? facts.comparison_gap + '，暂不比较进度。'
          : '与上周同日相比变化 ' + (facts.progress_change > 0 ? '+' : '') + facts.progress_change + ' 个百分点。'}
        {facts.gap_change != null && '实际与预计的差值变化 ' + (facts.gap_change > 0 ? '+' : '') + facts.gap_change + ' 个百分点。'}</p>
      <p>{facts.from} 至 {facts.through} 的投入按实际记录日期累计，包括尚未完成的待办。
        这段时间完成的待办里，{facts.timed} / {facts.completed} 项记过用时
        {facts.timed > 0 && '，累计 ' + facts.actual_minutes + ' 分钟（含跨期投入）'}。</p>
      {examples.length > 0 && <div>
        <small className="muted">最近完成的 {examples.length} 项 · 仅在本机显示明细</small>
        {examples.map((entry, i) => <div key={i} className="proof-action">
          <span>{entry.day.slice(5)}　{entry.title}</span>
          <small>{entry.actual_minutes == null ? '用时未记' : '实际 ' + entry.actual_minutes + ' 分钟'}</small>
        </div>)}
      </div>}
      <Link className="inline-link" to="/stats">核对执行记录 →</Link>
    </div>
  </details>
}

export function ReviewScope({ data, checked, setChecked, busy }) {
  if (!data.evidence) return null
  const entries = data.evidence.entries
  const refs = entries.filter(row => data.cited_ids.includes(row.id))
  return <div className="review-scope">
    <p>AI 调整会使用目标名称、指标与期限、下一任务、近期进度快照和 7 天执行汇总。
      {data.habit_done && '会告知模型今天已打卡，只建议准备下一次。'}可另外选择最多 5 条记录。</p>
    <details>
      <summary>本次附带 {checked.length} 条记录 · 查看发送范围</summary>
      {entries.map(row => <div className="proof-entry" key={row.id}>
        <label>
          <input type="checkbox" checked={checked.includes(row.id)} disabled={busy || (!checked.includes(row.id) && checked.length >= 5)}
            onChange={e => setChecked(e.target.checked ? [...checked, row.id] : checked.filter(id => id !== row.id))} />
          <span>{row.date} {row.title}<span className="entry-excerpt">{row.excerpt}</span></span>
        </label>
        <Link className="inline-link" to={original(row)}>原文</Link>
      </div>)}
      <small>{entries.length ? '仅发送勾选的日期、标题和所示摘录，不发送附件。' : '暂无可用记录。关联目标并开启分类和单条 AI 授权后可选。'}
        仅列出近期可用的关联记录，最多 20 条。私密记录始终排除。</small>
    </details>
    {data.source === 'ai' && <div className="proof-refs" role="status">
      {data.cached ? '本次复用缓存' : '本次由模型生成'} · 上次选择 {data.selected_ids.length} 条
      {refs.length ? refs.map((ref, i) => <Link key={ref.id} className="inline-link" to={original(ref)}>
        引用 {i + 1} · {(ref.title || ref.excerpt).slice(0, 24)}
      </Link>) : <span>模型未引用记录</span>}
    </div>}
  </div>
}
