import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { Loading } from './Feedback.jsx'
import { Stat } from './Stat.jsx'

const names = { plan: '计划', numeric: '数值', habit: '习惯', local: '本地建议', ai: 'AI 建议', existing: '沿用待办', unknown: '未标记' }

function Breakdown({ groups, title }) {
  return <div className="impact-group">
    <h3>{title}</h3>
    {Object.entries(groups).map(([key, stats]) => <div key={key}>
      <strong>{names[key] || '未标记'}</strong>
      <div>按期完成 {stats.completed} / {stats.mature} 项</div>
      <small className="muted">{stats.comparable
        ? '进度提高 ' + stats.improved + ' / ' + stats.comparable + ' 项可比样本'
        : '暂无可比进度'}</small>
    </div>)}
  </div>
}

export default function ReviewImpact({ revision }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let active = true
    setError('')
    api.get('/api/stats/review-impact')
      .then(result => { if (active) setData(result) })
      .catch(err => { if (active) setError(err.message) })
    return () => { active = false }
  }, [revision, retry])
  const t = data?.total
  return <section className="card impact" aria-label="复盘效果">
    <div className="section-heading"><h2>复盘效果</h2><span className="muted">近 90 天采纳的建议</span></div>
    {error ? <div role="alert">暂时无法查看复盘效果，{error}
      <button className="text-button" onClick={() => setRetry(n => n + 1)}>重试</button></div>
      : !data ? <Loading label="正在核对采纳记录…" /> : <>
        {data.focus.length > 0 && <div className="panel-soft">
          <strong>近 4 周持续投入，进度变化较小</strong>
          {data.focus.map(g => <div key={g.id} className="section-heading">
            <Link className="inline-link" to={'/goals?review=' + g.id}>{g.title} →</Link>
            <span>{g.weeks} 周有记录 · 共 {g.minutes} 分钟</span>
          </div>)}
          <small className="muted">每周同一天的进度相差不足 1 个百分点。请先核对进度是否漏记，再考虑调整做法。</small>
        </div>}
        {t.mature ? <>
          <div className="stat-grid">
            <Stat label="已满 7 天" value={t.mature} unit="项" />
            <Stat label="按期完成" value={t.completed} total={t.mature} unit="项" />
            <Stat label="可比样本中进度提高" value={t.comparable ? t.improved : '—'}
              total={t.comparable || undefined} unit="项" />
          </div>
          {t.gap_samples > 0 && <p>有 {t.gap_samples} 项能比较计划进度，其中 {t.gap_improved} 项的实际进度增幅超过预期。</p>}
          <p className="muted">采纳当天算第 1 天。按期完成的建议中，比较采纳时与满 7 天的进度。新增计划步骤时，用新增后的进度作基准。
            {t.comparable > 0 && '其中 ' + t.unchanged + ' 项持平，' + t.declined + ' 项下降。'}
            {t.missing > 0 && t.missing + ' 项缺少快照。'}{t.changed > 0 && t.changed + ' 项目标口径已变。'}
            {t.legacy > 0 && t.legacy + ' 项旧记录以采纳日快照为基准。'}
            同一目标可能有多次建议，进度变化也可能受其他因素影响。</p>
          <details>
            <summary>按目标类型和建议来源查看</summary>
            <div className="impact-groups">
              <Breakdown groups={data.tracking} title="目标类型" />
              <Breakdown groups={data.source} title="建议来源" />
            </div>
          </details>
        </> : !data.pending && <p className="muted">在<Link className="inline-link" to="/goals">目标复盘</Link>中采纳一条建议，7 天后可在这里查看完成情况和目标变化。</p>}
        {data.pending > 0 && <p className="muted">{data.pending} 项仍在观察中，满 7 天后纳入统计。</p>}
      </>}
  </section>
}
