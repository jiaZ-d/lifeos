import React, { useEffect, useId, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { Overlay } from './Modal.jsx'
import { Notice } from './Feedback.jsx'
import { Icon } from './Icon.jsx'

const labels = { split: '分两天做', schedule: '添加待办', adjust: '时间调整', year: '子目标', month: '月度规划', week: '周任务', action: '今日待办' }
const sources = { mixed: '本机与 AI 建议', rules: '本地规则', ai: 'AI 生成', cached: 'AI 缓存', local: '本地模板', fallback: '模型不可用，已改用本地模板' }
const scope = {
  year: '目标名称和说明', month: '目标名称、子目标和可用月数',
  week: '目标名称和月度任务', action: '周任务标题',
}

function Receipt({ batch, busy, undo }) {
  const [asking, setAsking] = useState(false)
  const result = batch.undo
  const split = batch.kind === 'split'
  const moving = batch.kind === 'adjust'
  const scheduled = batch.kind === 'schedule'
  return <details className="receipt">
    <summary>
      <span>{batch.source_title}</span>
      <small className="muted">{batch.created_at.slice(0, 16).replace('T', ' ')} · {labels[batch.kind]} ·
        {result ? ' 已撤销 ' + result.removed.length + ' 条' : split ? ' 保留原待办' : (moving ? ' 顺延 ' : ' 新增 ') + batch.created + ' 条'}</small>
    </summary>
    <div className="form-stack">
      <small>{scheduled && batch.origin === 'fallback' ? '已保留本机预览' : sources[batch.origin]} · {split ? '同一条待办只完成一次' : moving
        ? '共 ' + batch.proposed.length + ' 条，顺延 ' + batch.created + ' 条'
        : '原提案 ' + batch.proposed.length + ' 条 · 选中 ' + batch.selected.length + ' 条 · 跳过重复 ' + batch.skipped + ' 条'}</small>
      {batch.proposed.map(before => {
        const choice = batch.selected.find(row => row.position === before.position)
        const after = choice || before
        const kept = result?.kept.find(item => item.position === before.position)
        const state = !choice ? (moving ? '保留' : '未选') : choice.skip ? '已有安排' : kept ? kept.reason
          : result?.removed.includes(before.position) ? '已撤销' : split ? '已预留' : moving ? '已顺延' : '已添加'
        const describe = item => item.title + (item.minutes != null ? ' · ' + item.minutes + ' 分钟'
          : ' · ' + item.estimate_hours + ' 小时 · ' + ['','高','中','低'][item.priority] + '优先级')
        return <div key={before.position} className="receipt-line">
          <span className="badge">{state}</span>
          <span>{after.due_date && after.due_date.slice(0, 7) + ' · '}{describe(after)}
            {split && <small className="muted">{before.date} · 另在 {after.reserve_date} 预留 {after.reserve_minutes} 分钟</small>}
            {moving && <small className="muted">{before.date}{choice && ' → ' + after.date} · {before.reason}</small>}
            {describe(before) !== describe(after) && <small className="muted">原提案 · {describe(before)}</small>}
          </span>
        </div>
      })}
      {!result && batch.created > 0 && (asking ? <>
        <p>{split ? '当天可将两段时间合回原待办。完成、计时或修改后会保留当前安排。' : moving ? '仅在调整当天移回仍未改动的待办。已修改、完成或正在计时的待办会保留。'
          : '撤销会移除这批中未改动的项目。已编辑、开始、完成或有下级安排的项目将保留。'}</p>
        <div className="row">
          <button type="button" className="ghost" disabled={busy} onClick={() => setAsking(false)}>保留计划</button>
          <button type="button" className="danger" disabled={busy} onClick={() => undo(batch)}>确认撤销</button>
        </div>
      </> : <div><button type="button" className="ghost" disabled={busy} onClick={() => setAsking(true)}>
        <Icon name="undo" />{split ? '撤销分段安排' : moving ? '撤销这次调整' : scheduled ? '撤销这次添加' : '撤销这次拆解'}
      </button></div>)}
    </div>
  </details>
}

export function PlanHistory({ refresh, close, adjustments = false }) {
  const title = adjustments ? '调整记录' : '拆解记录'
  const id = useId()
  const [page, setPage] = useState(1)
  const [list, setList] = useState(null)
  const [notice, setNotice] = useState(null)
  const [pending, setPending] = useState(false)
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let active = true
    setList(null)
    setNotice(null)
    api.get('/api/plans/history?page=' + page + '&adjustments=' + adjustments)
      .then(res => { if (active) setList(res) })
      .catch(e => { if (active) setNotice({ text: e.message, error: true }) })
    return () => { active = false }
  }, [page, retry, adjustments])

  async function undo(batch) {
    setPending(true)
    setNotice(null)
    try {
      const updated = await api.post('/api/plans/' + batch.batch_key + '/undo')
      setList(current => ({ ...current, items: current.items.map(item => item.batch_key === updated.batch_key ? updated : item) }))
      setNotice({ text: '撤销了 ' + updated.undo.removed.length + ' 条，跳过 ' + updated.undo.kept.length + ' 条。' })
      await refresh()
    } catch (error) {
      setNotice({ text: error.message + ' 可刷新记录核对结果。', error: true })
    } finally {
      setPending(false)
    }
  }
  return <Overlay width={640} onClose={() => !pending && close()} labelledBy={id}>
    <div className="section-heading">
      <h2 className="modal-title" id={id}>{title}</h2>
      <button className="ghost" disabled={pending} onClick={close}>关闭</button>
    </div>
    <Notice notice={notice} />
    {notice?.error && <button className="ghost" onClick={() => setRetry(n => n + 1)}>刷新记录</button>}
    <div className="plan-scroll">
      {!list && !notice && <p role="status">正在读取记录…</p>}
      {list && !list.items.length && <p className="muted">还没有{title}。取消的预览不会保存在这里。</p>}
      {list?.items.map(batch => <Receipt key={batch.batch_key} batch={batch} busy={pending} undo={undo} />)}
    </div>
    {(page > 1 || list?.more) && <div className="row">
      <button className="ghost" disabled={page === 1 || pending} onClick={() => setPage(page - 1)}>上一页</button>
      第 {page} 页
      <button className="ghost" disabled={!list?.more || pending} onClick={() => setPage(page + 1)}>下一页</button>
    </div>}
  </Overlay>
}

function editPayload(row, action) {
  return { position: row.position, title: row.title.trim(), ...(action
    ? { minutes: Number(row.minutes) }
    : { estimate_hours: Number(row.estimate_hours), priority: Number(row.priority) }) }
}

function PlanPreview({ request, close, saved }) {
  const id = useId()
  const { source, kind } = request
  const [draft, setDraft] = useState(null)
  const [rows, setRows] = useState([])
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const action = kind === 'action'
  const selected = rows.filter(row => row.checked)
  const total = selected.reduce((n, row) => n + Number(action ? row.minutes : row.estimate_hours), 0)
  const change = (target, patch) => setRows(old => old.map(r => r === target ? { ...r, ...patch } : r))
  const confirm = async event => {
    event.preventDefault()
    if (!selected.length || busy) return
    setBusy('saving')
    setError('')
    try {
      const result = await api.post('/api/plans/confirm', { ticket: draft.ticket, items: selected.map(row => editPayload(row, action)) })
      if (result.batch_key !== draft.batch_key || !Number.isInteger(result.created)) throw new Error('未收到保存回执，请核对拆解记录。')
      await saved(result)
    } catch (e) {
      setError(e.message + ' 可使用同一预览重试，也可以在拆解记录中核对。')
      setBusy('')
    }
  }
  async function generate(local) {
    setBusy('generating')
    setError('')
    try {
      const data = await api.post('/api/plans/preview', { source_id: source.id, kind, local })
      if (!data.ticket || !data.items?.length) throw new Error('服务版本不匹配，未保存。请重启服务并刷新页面。')
      setDraft(data)
      const first = data.items.findIndex(row => !row.duplicate)
      setRows(data.items.map((row, index) => ({ ...row, checked: action ? index === first : !row.duplicate })))
    } catch (e) {
      setError(e.message === '404' ? '预览不可用，请重启服务并刷新页面。' : e.message)
    } finally {
      setBusy('')
    }
  }
  const saving = busy === 'saving'
  return <Overlay onClose={() => !saving && close()} labelledBy={id} width={draft ? 660 : 460}>
    <div className="section-heading">
      <h2 id={id} className="modal-title">{labels[kind]}预览</h2>
      <span className="badge">{draft ? sources[draft.origin] : '确认前不会新增'}</span>
    </div>
    <p className="plan-source">{draft?.source_title || source.title}</p>
    {error && <div role="alert" className="notice error">{error}</div>}
    {!draft ? <>
      <p className="modal-body">AI 预览会向配置的模型发送{scope[kind]}，不附带记录和笔记。也可以直接用本地模板。</p>
      {busy && <p role="status">正在生成并核对已有安排…</p>}
      <div className="modal-actions row">
        <button type="button" className="text-button" onClick={close}>取消</button>
        <button type="button" className="ghost" disabled={!!busy} onClick={() => generate(true)}>使用本地模板</button>
        <button type="button" disabled={!!busy} onClick={() => generate(false)}><Icon name="sparkle" />生成预览</button>
      </div>
    </> : <form className="plan-edit" onSubmit={confirm}>
      <div className="plan-scroll">
        {action && rows.length > 1 && <p className="muted">只预选一条新待办。勾选你今天愿意做的步骤。</p>}
        {rows.map(row => {
          const i = row.position + 1
          const monthlyTaken = row.duplicate && kind === 'month'
          return <div key={i} className={'proposal-row' + (row.checked ? ' selected' : '')}>
            <label className="check">
              <input type="checkbox" disabled={saving || monthlyTaken} aria-label={'选择第 ' + i + ' 项'}
                checked={row.checked} onChange={e => change(row, { checked: e.target.checked })} />
              {row.due_date?.slice(0, 7) || '第 ' + i + ' 项'}
              {row.duplicate && <small className="muted">{monthlyTaken ? '本月已有安排' : '已有同名项，原样保存会跳过'}</small>}
            </label>
            <textarea rows={2} aria-label={'第 ' + i + ' 项标题'} maxLength={256} required disabled={!row.checked || saving}
              value={row.title} onChange={e => change(row, { title: e.target.value.replace(/[\r\n]+/g, ' ') })} />
            <div className="proposal-options">
              {action ? <label>预计 <input type="number" aria-label={'第 ' + i + ' 项分钟'} min={1} max={240} required
                value={row.minutes} disabled={!row.checked || saving} onChange={e => change(row, { minutes: e.target.value })} /> 分钟</label>
                : <>
                  <label>预计 <input type="number" aria-label={'第 ' + i + ' 项小时'} min="0.001" max={8760} step="any" required
                    value={row.estimate_hours} disabled={!row.checked || saving} onChange={e => change(row, { estimate_hours: e.target.value })} /> 小时</label>
                  <select aria-label={'第 ' + i + ' 项优先级'} value={row.priority} disabled={!row.checked || saving}
                    onChange={e => change(row, { priority: e.target.value })}>
                    <option value="1">高优先级</option><option value="2">中优先级</option><option value="3">低优先级</option>
                  </select>
                </>}
            </div>
          </div>
        })}
      </div>
      <div className="section-heading plan-confirm">
        <span>已选 {selected.length} / {rows.length} 项 · 约 {Number(total.toFixed(2))} {action ? '分钟' : '小时'}</span>
        <div className="row">
          <button type="button" disabled={saving} className="ghost" onClick={close}>取消</button>
          <button disabled={saving || !selected.length || selected.some(row => !row.title.trim())}>
            {saving ? '保存中…' : '确认添加'}
          </button>
        </div>
      </div>
    </form>}
  </Overlay>
}

export function usePlanDialog({ reload, setNotice, reveal }) {
  const [request, setRequest] = useState(null)
  const close = () => setRequest(null)
  const history = () => setRequest({ history: true })
  const saved = async batch => {
    close()
    if (batch.undone_at) {
      setNotice({ text: '本批次已撤销，未重复添加。' })
    } else {
      reveal?.(request)
      const label = labels[batch.kind]
      const message = (batch.replayed ? '本批已处理，沿用首次确认结果。' : '') + sources[batch.origin] +
        ' · 新增 ' + batch.created + ' 条' + label + (batch.skipped ? '，跳过 ' + batch.skipped + ' 条已有安排。' : '。')
      setNotice({ text: <>{message}
        <button className="text-button" onClick={history}>查看与撤销</button>
        {batch.kind === 'action' && <Link to="/">查看今日待办 →</Link>}
      </> })
    }
    try { await reload() } catch { setNotice({ text: '已收到回执，列表刷新失败。请刷新页面核对。', error: true }) }
  }
  return {
    open: (source, kind) => { setNotice(null); setRequest({ source, kind }) },
    historyButton: <button className="ghost" type="button" onClick={history}>拆解记录</button>,
    dialog: request?.history
      ? <PlanHistory refresh={async () => { setNotice(null); await reload() }} close={close} />
      : request ? <PlanPreview request={request} close={close} saved={saved} /> : null,
  }
}
