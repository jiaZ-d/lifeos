import React, { useEffect, useRef, useState } from 'react'
import { api } from '../api.js'
import { Page } from '../components/Page.jsx'
import { Icon } from '../components/Icon.jsx'
import { Check, Field } from '../components/Field.jsx'
import { Segmented } from '../components/Segmented.jsx'
import { Callout, Notice } from '../components/Feedback.jsx'
import { chartColors, useChart } from '../lib/chart.js'
import { DIMENSION_CN, CONFIDENCE_CN, formatDateTime } from '../lib/format.js'

const HORIZONS = [1, 3, 5, 10, 20]

function Radar({ report }) {
  const ref = useRef(null)
  useChart(ref, () => {
    const colors = chartColors()
    const dims = Object.keys(report.radar)
    return {
      radar: { indicator: dims.map((d) => ({ name: DIMENSION_CN[d] || d, max: 10 })), axisName: { color: colors.text, fontSize: 12 } },
      series: [{
        type: 'radar',
        data: [
          { name: '现状', value: dims.map((d) => report.radar[d]?.[0] ?? 0), areaStyle: { opacity: 0.18, color: colors.muted }, lineStyle: { color: colors.muted }, itemStyle: { color: colors.muted } },
          { name: '推演后', value: dims.map((d) => report.radar[d]?.[1] ?? 0), areaStyle: { opacity: 0.18, color: colors.primary }, lineStyle: { color: colors.primary }, itemStyle: { color: colors.primary } },
        ],
      }],
      legend: { bottom: 0, textStyle: { color: colors.text, fontSize: 12 } },
    }
  }, [report])
  return <div ref={ref} className="chart" style={{ height: 320 }} />
}

export default function Projections() {
  const [history, setHistory] = useState([])
  const [latest, setLatest] = useState(null)
  const [form, setForm] = useState({
    horizon_years: 10,
    health: 5, finance: 5, career: 5, relationship: 5, growth: 5,
    society_trend: '', industry: '', role: '', industry_years: '', use_personal_data: false,
  })
  const [busy, setBusy] = useState(false)
  const [suggestions, setSuggestions] = useState(null)
  const [suggBusy, setSuggBusy] = useState(false)
  const [applied, setApplied] = useState([])
  const [applying, setApplying] = useState(null) // title currently being applied
  const [existingGoalTitles, setExistingGoalTitles] = useState(new Set())
  const [notice, setNotice] = useState(null) // { text, error? }

  const load = async () => {
    const h = await api.get('/api/projections')
    setHistory(h)
    setLatest(h[0] || null)
    // restore persisted suggestions + applied state after refresh
    if (h[0]?.suggestions?.length) {
      setSuggestions({ suggestions: h[0].suggestions, degraded: false, persisted: true })
    }
    try {
      const goals = await api.get('/api/goals')
      setExistingGoalTitles(new Set(goals.map((g) => g.title)))
    } catch { /* goals not critical here */ }
    return h[0] || null
  }
  useEffect(() => { load().catch((error) => setNotice({ text: error.message, error: true })) }, [])

  const gen = async () => {
    setBusy(true)
    setNotice(null)
    setSuggestions(null)
    setApplied([])
    try {
      const body = {
        horizon_years: +form.horizon_years,
        questionnaire: {
          health: +form.health, finance: +form.finance, career: +form.career,
          relationship: +form.relationship, growth: +form.growth,
        },
        society_trend: form.society_trend || null,
        industry: form.industry || null,
        role: form.role || null,
        industry_years: form.industry_years ? +form.industry_years : null,
        use_personal_data: form.use_personal_data,
      }
      const p = await api.post('/api/projections', body)
      await load()
      setLatest((prev) => p.report ? { ...prev, ...p, report: p.report } : prev)
      const s = await api.post(`/api/projections/${p.id}/suggest-goals`, { horizon_years: +form.horizon_years })
      setSuggestions(s)
    } catch (ex) {
      setNotice({ text: ex.message, error: true })
    }
    setBusy(false)
  }

  const loadSuggestions = async () => {
    if (!latest) return
    setSuggBusy(true)
    setNotice(null)
    try {
      const s = await api.post(`/api/projections/${latest.id}/suggest-goals`, {
        horizon_years: latest.horizon_years || +form.horizon_years,
      })
      setSuggestions(s)
    } catch (ex) {
      setNotice({ text: ex.message, error: true })
    }
    setSuggBusy(false)
  }

  const applySuggestion = async (s) => {
    setApplying(s.title)
    try {
      const r = await api.post('/api/projections/apply-suggestion', {
        title: s.title, description: s.description, dimension: s.dimension, with_tasks: true,
        use_personal_data: latest?.input?.use_personal_data === true,
      })
      setApplied([...applied, s.title])
      setExistingGoalTitles(new Set([...existingGoalTitles, s.title]))
      setNotice({
        text: r.degraded
          ? `目标「${s.title}」已创建（AI 不可用，仅生成年度任务模板，可在目标页手动拆解）`
          : `目标「${s.title}」已创建，并生成 ${r.tasks_created} 个任务。`,
      })
    } catch (ex) {
      setNotice({ text: ex.message, error: true })
    }
    setApplying(null)
  }

  const h = latest?.horizon_years || +form.horizon_years
  const confidence = latest?.report?.confidence || latest?.confidence
  const report = latest?.report || {}
  const confidenceBadge = (value) => `badge ${value === 'low' ? 'red' : 'green'}`

  return (
    <Page title="未来推演" desc="比较两种情景，选出本周能验证的一个行动。">
      <Callout tone="warn" icon="alert">AI 生成内容，仅供参考，不构成任何投资、职业或医疗建议。</Callout>

      <Notice notice={notice} />

      <section className="card">
        <div className="section-heading"><h2>推演输入</h2></div>
        <div className="row bottom">
          <div className="field">
            <span className="field-label">推演年数</span>
            <Segmented label="推演年数" options={HORIZONS.map((y) => [String(y), `${y} 年`])}
              value={String(form.horizon_years)} onChange={(value) => setForm({ ...form, horizon_years: +value })} />
          </div>
          <Check label="使用已授权的记录、健康摘要和目标" checked={form.use_personal_data}
            onChange={(e) => setForm({ ...form, use_personal_data: e.target.checked })} />
        </div>
        <p className="muted" id="projection-scale">按当前状况为各项打分。1 分表示很不满意，10 分表示非常满意。默认 5 分，可逐项调整。</p>
        <div className="field-grid five">
          {Object.entries(DIMENSION_CN).map(([d, label]) => (
            <Field key={d} label={label}>
              <select aria-label={`${label}自评`} aria-describedby="projection-scale" value={form[d]}
                onChange={(e) => setForm({ ...form, [d]: e.target.value })}>
                {Array.from({ length: 10 }, (_, i) => i + 1).map((n) => <option key={n}>{n}</option>)}
              </select>
            </Field>
          ))}
        </div>
        <div className="field-grid three">
          <Field label="所在行业"><input placeholder="如：互联网" value={form.industry}
            onChange={(e) => setForm({ ...form, industry: e.target.value })} /></Field>
          <Field label="岗位"><input value={form.role}
            onChange={(e) => setForm({ ...form, role: e.target.value })} /></Field>
          <Field label="工作年限（年）"><input type="number" min="0" value={form.industry_years}
            onChange={(e) => setForm({ ...form, industry_years: e.target.value })} /></Field>
        </div>
        <Field label="社会趋势假设" hint="留空则由 AI 判断" className="trend-field"><input value={form.society_trend}
          onChange={(e) => setForm({ ...form, society_trend: e.target.value })} /></Field>
        <div className="row">
          <button type="button" onClick={gen} disabled={busy}>
            <Icon name="sparkle" />{busy ? '推演中…' : `生成 ${form.horizon_years} 年推演`}
          </button>
        </div>
        <p className="muted toolbar-hint">配置模型后，手动填写的内容会发给模型服务。勾选后还会附上符合记录授权的摘要和进行中的目标标题。</p>
      </section>

      {latest && (
        <section className="card">
          <div className="section-heading">
            <h2>{h} 年推演</h2>
            <div className="row">
              <span className="muted">{formatDateTime(latest.created_at)}</span>
              <span className={confidenceBadge(confidence)}>置信度 {CONFIDENCE_CN[confidence] || '待评估'}</span>
            </div>
          </div>
          <p className="muted">{latest.input?.use_personal_data
            ? `近 90 天有 ${latest.input.observed_days ?? '未知'} 个不同日期的已授权记录`
            : '依据本次问卷和手动填写的假设'}</p>
          {!!Object.keys(report.radar || {}).length && <Radar report={report} />}
          {latest.input?.referenced_goals?.length > 0 && (
            <p className="muted">本次推演参考的目标：{latest.input.referenced_goals.join('、')}</p>
          )}
          <h3 className="sub-heading">两种情景</h3>
          <div className="scenario-grid">
            <div className="scenario"><h4>维持当前投入</h4><p>{report.maintained}</p></div>
            <div className="scenario"><h4>调整投入与行动</h4><p>{report.improved}</p></div>
          </div>
          {report.milestones?.length > 0 && <>
            <h3 className="sub-heading">里程碑</h3>
            <table className="milestones">
              <thead><tr><th>时间</th><th>个人线</th><th>行业线</th></tr></thead>
              <tbody>
                {report.milestones.map((m, i) => (
                  <tr key={i}><td>{m.year}</td><td>{m.personal}</td><td>{m.industry}</td></tr>
                ))}
              </tbody>
            </table>
          </>}
          {report.key_variables?.length > 0 && <>
            <h3 className="sub-heading">关键变量</h3>
            <div className="row">{report.key_variables.map((v, i) => <span className="badge" key={i}>{v}</span>)}</div>
          </>}
          {report.external_trends && <>
            <h3 className="sub-heading">外部趋势假设</h3>
            <dl className="fact-list">
              <dt>社会</dt><dd>{report.external_trends.society}</dd>
              <dt>行业</dt><dd>{report.external_trends.industry}</dd>
            </dl>
          </>}
        </section>
      )}

      {latest && (
        <section className="card">
          <div className="section-heading">
            <h2>建议你设定的目标</h2>
            <button type="button" className="ghost" onClick={loadSuggestions} disabled={suggBusy}>
              <Icon name="sparkle" />
              {suggBusy ? '生成建议中…' : suggestions ? '重新生成建议' : '基于本次推演生成建议'}
            </button>
          </div>
          {!suggestions && <p className="muted">点右上角，AI 会基于推演结果建议你应当设定哪些目标；确认后自动创建目标并逐级生成任务计划。</p>}
          {suggestions?.degraded && <p className="muted">AI 不可用，以下为基于关键变量的模板建议。</p>}
          {suggestions && suggestions.suggestions?.length === 0 && <p className="muted">未生成建议，请重试。</p>}
          {suggestions?.suggestions?.map((s, i) => (
            <div className="list-item" key={i}>
              <div className="list-copy">
                <div className="row">
                  <b>{s.title}</b>
                  <span className="badge">{DIMENSION_CN[s.dimension] || s.dimension}</span>
                </div>
                <div className="muted">{s.description}</div>
              </div>
              {applied.includes(s.title) || existingGoalTitles.has(s.title)
                ? <span className="badge green">已创建</span>
                : <button type="button" disabled={applying !== null} onClick={() => applySuggestion(s)}>
                    <Icon name="sparkle" />{applying === s.title ? '生成中…（约十几秒）' : '采纳并生成计划'}
                  </button>}
            </div>
          ))}
        </section>
      )}

      {history.length > 0 && (
        <section className="card">
          <div className="section-heading">
            <h2>历史推演</h2>
            <span className="muted">共 {history.length} 份</span>
          </div>
          {history.map((item) => (
            <div className="list-item" key={item.id}>
              <div className="row list-copy">
                <b>{item.horizon_years || 10} 年推演</b>
                <span className="muted">{formatDateTime(item.created_at)}</span>
                <span className={confidenceBadge(item.confidence)}>置信度 {CONFIDENCE_CN[item.confidence || 'medium']}</span>
              </div>
              <button type="button" className="text-button" onClick={() => setLatest(item)}>查看</button>
            </div>
          ))}
        </section>
      )}
    </Page>
  )
}
