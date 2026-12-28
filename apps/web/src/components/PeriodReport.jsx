import React, { useEffect, useState } from 'react'
import { Link, useBlocker, useOutletContext } from 'react-router-dom'
import { api } from '../api.js'
import { CATEGORY_CN } from '../lib/format.js'
import { draftKey, readDraft, writeDraft } from '../lib/drafts.js'
import DraftShelf from './DraftShelf.jsx'
import { Icon } from './Icon.jsx'
import { Markdown } from './Markdown.jsx'
import { Notice } from './Feedback.jsx'
import { ConfirmModal } from './Modal.jsx'

const reportPreview = data => data?.form?.content
const labels = { week: '周报', month: '月报', year: '年报' }
const sourceNames = { ai: 'AI 生成', local: '本地生成', edited: '已编辑' }

export default function PeriodReport({ data, canLeave, sectionRef, back }) {
  const { view, period_key: period, period_label: label } = data
  const storageKey = draftKey(useOutletContext(), 'report-' + view + '-' + period)
  const path = '/api/timeline/reports/' + view + '/' + encodeURIComponent(period)
  const [report, setReport] = useState(null)
  const [draft, setDraft] = useState(() => {
    const saved = readDraft(storageKey, null)
    return typeof saved?.form?.content === 'string' ? saved.form : null
  })
  const [editing, setEditing] = useState(false)
  const [kept, setKept] = useState(true)
  const [busy, setBusy] = useState(false)
  const [candidate, setCandidate] = useState(null)
  const [sample, setSample] = useState(null)
  const sampleOpen = !!sample?.samples
  const [confirm, setConfirm] = useState('')
  const [notice, setNotice] = useState(null)
  const [retry, setRetry] = useState(0)
  const unsafe = !!draft && !kept
  const blocker = useBlocker(unsafe)
  const stale = draft && report && draft.version !== report.version

  useEffect(() => {
    const request = new AbortController()
    const { signal } = request
    api.get(path, { signal }).then(saved => { if (!signal.aborted) setReport(saved) })
      .catch(e => { if (!signal.aborted) setNotice({ text: e.message, error: true }) })
    return () => request.abort()
  }, [path, retry])

  useEffect(() => {
    if (!unsafe) return
    const guard = () => window.confirm('本机草稿未能保存，切换后会丢失未保存的文字。确定离开？')
    const warn = e => { e.preventDefault(); e.returnValue = '' }
    canLeave.current = guard
    window.addEventListener('beforeunload', warn)
    return () => { canLeave.current = null; window.removeEventListener('beforeunload', warn) }
  }, [unsafe, canLeave])
  useEffect(() => {
    if (blocker.state === 'blocked') {
      if (canLeave.current?.()) blocker.proceed()
      else blocker.reset()
    }
  }, [blocker, canLeave])

  function changeDraft(content, version = draft?.version || report.version) {
    const next = content == null || (content === report.content_md && version === report.version)
      ? null : { content, version }
    setDraft(next)
    setKept(writeDraft(storageKey, next ? { form: next } : null))
  }

  async function run(operation) {
    if (busy) return
    setBusy(true)
    setNotice(null)
    setConfirm('')
    try {
      await operation()
    } catch (e) {
      if (e.status === 412) {
        setSample({ stale: true })
      }
      if (e.status === 409) {
        setCandidate(null)
        setRetry(n => n + 1)
      }
      setNotice({ text: e.message, error: true })
    } finally {
      setBusy(false)
    }
  }

  // Retain the reviewed revision for the next AI request, but release
  // the excerpts as soon as the reader closes the preview.
  function closeSample() {
    if (sampleOpen) setSample({ revision: sample.revision })
  }

  function inspect() {
    if (busy) return
    if (sampleOpen) return closeSample()
    run(async () => setSample(await api.get(path + '/sample')))
  }

  function generate(localOnly) {
    run(async () => {
      const result = await api.post('/api/timeline/reports/' + (localOnly ? 'local' : 'generate'), {
        period_type: view, period_key: period, compact: true,
        expected_sample: localOnly ? undefined : sample?.revision,
      })
      closeSample()
      if (result.preview) {
        if (result.version !== report.version) setReport(await api.get(path))
        setCandidate(result)
      } else {
        setReport(result)
        setNotice({ text: result.source === 'local' ? '已在本机生成摘要。' : '已生成报告，可继续编辑。' })
      }
    })
  }

  function store(body) {
    run(async () => {
      const result = await api.put(path, body)
      setReport(result)
      setCandidate(null)
      setEditing(false)
      if (draft) changeDraft(null)
      setNotice({ text: '已保存。' + (result.can_restore ? '可恢复上一版。' : '') })
    })
  }

  function onConfirm() {
    if (confirm === 'discard') {
      changeDraft(null)
      setEditing(false)
      setConfirm('')
    } else run(async () => {
      setReport(await api.post(path + '/restore', { version: report.version }))
      setNotice({ text: '已恢复上一版。再次恢复可以切回。' })
    })
  }

  return <section ref={sectionRef} tabIndex={-1} className="card report" aria-label={labels[view]}
    data-reviewing={busy || sampleOpen || editing || Boolean(candidate) || undefined}>
    <div className="report-head">
      <div className="t"><Icon name="timeline" size={15} />{labels[view]} · {label}
        {report?.exists && <span className="badge">{sourceNames[report.source] || '历史版本'}</span>}
      </div>
      {back && <button type="button" className="text-button" onClick={back}>回到本期概览 ↑</button>}
      {!report && notice && <button className="ghost" onClick={() => { setNotice(null); setRetry(n => n + 1) }}>重试</button>}
      {report && !editing && !candidate && <div className="row">
        {!draft && <>
          <button type="button" className="ghost" disabled={busy} onClick={() => generate(true)}>仅本机生成</button>
          <button type="button" disabled={busy || sample?.stale} onClick={() => generate(false)}>
            <Icon name="sparkle" />{report.exists ? 'AI 重新生成' : 'AI 生成'}
          </button>
        </>}
        {(report.exists || draft) && <button className="ghost" disabled={busy} onClick={() => { closeSample(); setEditing(true) }}>
          <Icon name="edit" />{draft ? '继续编辑草稿' : '编辑'}
        </button>}
        {!draft && report.can_restore && <button className="text-button" disabled={busy} onClick={() => setConfirm('restore')}>恢复上一版</button>}
      </div>}
    </div>
    <div className="report-scope">
      <p className="muted">本期共 {data.overview.entries} 条记录，当前可用于摘要的有 {data.usable_entries} 条。私密与未授权记录不参与。</p>
      {report && !editing && !candidate && !draft && <>
        <p className="muted">仅本机生成不调用模型。使用 AI 时只发送周期、授权数量、分类统计和最多 40 条摘录。</p>
        <button type="button" className="text-button" aria-expanded={sampleOpen} aria-disabled={busy}
          onClick={inspect}>{sampleOpen ? '收起 AI 摘录' : sample?.stale ? '重新核对摘录' : '查看 AI 摘录'}</button>
        {sampleOpen && <div className="report-sample panel-soft" role="region" aria-label="本次 AI 摘录">
          <strong>获准 {sample.total_entries} 条 · 选取 {sample.samples.length} 条</strong>
          <div className="report-totals">
            {Object.entries(sample.category_counts).map(([key, n]) =>
              <span key={key}>{CATEGORY_CN[key] || key} {n}</span>)}
          </div>
          {sample.samples.length ? <>
            <p className="muted">按分类和时间选取，保留每类的首尾。核对后若发送内容变化，会暂停生成。</p>
            <ol tabIndex={0} aria-label="按时间排列的摘录">
              {sample.samples.map(([key, text], i) => <li key={i}>
                <span className={'badge cat cat-' + key}>{CATEGORY_CN[key] || key}</span> {text || '（无文字）'}
              </li>)}
            </ol>
          </> : <p>当前没有可用摘录，生成时不会调用模型。</p>}
        </div>}
      </>}
      {view === 'week' && <Link to="/goals">查看最近 7 天目标变化与采纳结果 →</Link>}
      {busy && <p className="muted" role="status">处理中…</p>}
    </div>
    <Notice notice={notice} />
    {!draft && !editing && !candidate && <DraftShelf storageKey={storageKey} preview={reportPreview} />}
    {report && editing && <div className="report-body">
      {stale && <div className="notice" role="alert">已保存的版本有变化。请核对下方最新版，草稿仍在。
        <button type="button" className="text-button" onClick={() => changeDraft(draft.content, report.version)}>已核对，沿用草稿</button>
      </div>}
      <textarea className="report-editor" aria-label="报告正文" autoFocus disabled={busy} maxLength={1000000}
        value={draft?.content ?? report.content_md} onChange={e => changeDraft(e.target.value)} />
      <div className="edit-bar">
        <span role="status" className="muted">{unsafe ? '本机草稿写入失败，请先保存或复制。'
          : draft ? '草稿仅保存在此浏览器，切换周期后可继续。' : '编辑时将在此浏览器保留普通文本草稿。'}</span>
        <div className="row">
          {draft && <button className="text-button destructive" disabled={busy} onClick={() => setConfirm('discard')}>放弃草稿</button>}
          <button className="ghost" disabled={busy || unsafe} onClick={() => setEditing(false)}>{draft ? '稍后再写' : '取消'}</button>
          <button disabled={busy || !!stale || !draft} onClick={() => store({ content_md: draft.content, version: draft.version })}>保存修改</button>
        </div>
      </div>
    </div>}
    {report && (!editing || stale) && <div className="report-body">
      {(candidate || stale) && <strong>当前保存版</strong>}
      {report.exists ? <Markdown content={report.content_md} /> : <p className="muted">本期尚未生成{labels[view]}。</p>}
    </div>}
    {candidate && <div className="panel-soft report-candidate">
      <strong>新版本预览 · {sourceNames[candidate.source]}</strong>
      <Markdown content={candidate.content_md} />
      <div className="row">
        <button className="ghost" disabled={busy} onClick={() => setCandidate(null)}>保留当前版</button>
        <button disabled={busy} onClick={() => store({ content_md: candidate.content_md, version: candidate.version, ticket: candidate.ticket })}>采用新版本</button>
      </div>
    </div>}
    <ConfirmModal open={!!confirm} title={confirm === 'discard' ? '放弃这份本机草稿？' : '恢复上一版？'}
      body={confirm === 'discard' ? '已保存的报告会保留。' : '会将当前版本与上一版互换，仅保留这两个版本。'}
      confirm={confirm === 'discard' ? '确认放弃' : '确认恢复'} onCancel={() => setConfirm('')} onConfirm={onConfirm} />
  </section>
}
