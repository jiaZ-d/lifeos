import React, { useEffect, useId, useState } from 'react'
import { api } from '../api.js'
import { Overlay } from './Modal.jsx'
import { PlanHistory } from './PlanDialog.jsx'
import DailyProposal from './DailyProposal.jsx'

function DayLoad({ when, used, limit, before }) {
  const rest = limit == null ? null : limit - used
  return <div className="adjust-load">
    <small>{when} · 原有 {before} 分钟</small>
    <strong>{used} <span>分钟</span></strong>
    {rest == null ? <span>请填写可用时间</span> : <>
      <progress aria-label={when + '安排时间'} max={Math.max(1, limit)} value={used} />
      <span className={rest < 0 ? 'over' : ''}>{rest < 0 ? '超出 ' + -rest : '剩余 ' + rest} 分钟</span>
    </>}
  </div>
}

function Adjustment({ data, close, applied, edit }) {
  const id = useId()
  const { date, budget } = data
  const open = data.actions.filter(row => row.status === 'open')
  const total = open.reduce((sum, row) => sum + row.minutes, 0)
  const regular = budget.limit == null ? 1440 : Math.max(0, budget.limit - budget.used + total)
  const [remaining, setRemaining] = useState(String(Math.min(total, regular)))
  const [tomorrow, setTomorrow] = useState(budget.limit == null ? '' : String(budget.limit))
  const [rules, setRules] = useState({})
  const [expanded, setExpanded] = useState({})
  const [preview, setPreview] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const valid = (text, limit) => text !== '' && Number.isInteger(Number(text)) && Number(text) >= 0 && Number(text) <= limit
  const [part, setPart] = useState(null)
  const override = Number(remaining) > regular
  const ready = valid(remaining, 1440) && (tomorrow === '' || valid(tomorrow, budget.limit ?? 1440))
  const body = JSON.stringify({
    date, override_today: override, remaining: Number(remaining), tomorrow_limit: tomorrow === '' ? null : Number(tomorrow),
    locked: open.filter(a => rules[a.id]?.locked).map(a => a.id),
    preferred: open.filter(a => rules[a.id]?.preferred).map(a => a.id),
    dependencies: open.filter(a => rules[a.id]?.after).map(a => ({ id: a.id, after: rules[a.id].after })),
  })
  const latest = ready && preview?.body === body ? preview.result : null
  const split = latest?.splits?.find(s => s.id === part) || (!latest?.can_confirm && latest?.splits?.[0])
  const choice = split || (latest?.can_confirm && latest)
  const current = new Map(open.map(row => [row.id, row]))
  const proposals = new Map(latest?.items.map(item => [item.id, item]))
  const stale = latest && (latest.daily_limit !== budget.limit || latest.completed_plan !== budget.used - total ||
    latest.items.length !== open.length || latest.items.some(item => current.get(item.id)?.version !== item.version))
  const moveCount = latest?.items.filter(row => row.move).length || 0
  function setRule(key, patch) {
    setRules(current => ({ ...current, [key]: { ...current[key], ...patch } }))
  }
  useEffect(() => {
    let active = true
    setError('')
    setPreview(null)
    setPart(null)
    if (!ready) return
    const handle = setTimeout(async () => {
      try {
        const result = await api.post('/api/today/adjust/preview', JSON.parse(body))
        if (active) setPreview({ body, result })
      } catch (e) {
        if (active) setError(e.message)
      }
    }, 160)
    return () => { active = false; clearTimeout(handle) }
  }, [ready, body, retry])

  async function confirm() {
    if (!choice?.ticket || busy || stale) return
    setBusy(true)
    setError('')
    try {
      const receipt = await api.post('/api/today/adjust/confirm', { ticket: choice.ticket })
      if (receipt.batch_key !== choice.batch_key) throw new Error('没有收到本次调整的回执。')
      applied(receipt)
    } catch (err) {
      setError(err.message + ' 可重试同一批次或查看调整记录。')
      setBusy(false)
    }
  }
  const hint = stale ? '待办已更新，请刷新今日页后重新安排。' : !ready ? '请填 0–1440 的整数，明天的安排需在每日预算内。'
    : !latest ? (error ? '' : '正在核对安排…')
    : split ? '今天先做 ' + split.first + ' 分钟，明天预留 ' + split.later + ' 分钟。'
    : latest.tomorrow_limit == null && latest.today_before > latest.remaining
      ? '请先填写明天可用的分钟数，核对能否顺延或分两天做。'
    : latest.conflicts.length ? latest.conflicts.join(' ')
    : moveCount ? '把 ' + moveCount + ' 条待办移到 ' + latest.tomorrow + '，共 ' + latest.shifted + ' 分钟。'
    : '现有安排可以留在今天，无需顺延。'
  return <Overlay onClose={() => !busy && close()} labelledBy={id} width={660}>
    <div className="section-heading">
      <h2 className="modal-title" id={id}>重新安排今天</h2>
      <span className="badge">本地预览 · 尚未改期</span>
    </div>
    <div className="plan-scroll adjust-scroll">
      <div className="adjust-columns">
        <label className="field">今天还剩几分钟？
          <input type="number" min={0} max={1440} disabled={busy} value={remaining} onChange={e => setRemaining(e.target.value)} />
        </label>
        <label className="field">明天共可用几分钟？
          <input type="number" min={0} max={budget.limit ?? 1440} placeholder="含已安排的时间"
            disabled={busy} value={tomorrow} onChange={e => setTomorrow(e.target.value)} />
        </label>
      </div>
      <div className="row adjust-presets">
        {[15, 30, 45, 60, 90].map(n =>
          <button type="button" className={remaining === String(n) ? '' : 'ghost'} disabled={busy}
            aria-pressed={remaining === String(n)} onClick={() => setRemaining(String(n))} key={n}>{n} 分</button>)}
      </div>
      <small className={override ? 'adjust-alert' : 'muted'}>
        {budget.limit != null && <>日预算 {budget.limit} 分钟，已完成的安排占 {budget.used - total} 分钟。
          {data.summary.actual_minutes != null && '今天已记 ' + data.summary.actual_minutes + ' 分钟。'}
          {override && '本次按 ' + remaining + ' 分钟安排，超出常规剩余的 ' + regular + ' 分钟。'}</>}
        仅调整这次安排，日预算不变。
      </small>
      {latest?.splits?.length > 0 && !stale && <div className="adjust-fixes">
        <strong>{latest.can_confirm || latest.splits.length > 1 ? '选择安排' : '分两天做'}</strong>
        {latest.can_confirm && <label className="check">
          <input type="radio" name="adjust" disabled={busy} checked={!split} onChange={() => setPart(null)} />
          整条顺延 · {moveCount} 条，合计 {latest.shifted} 分钟
        </label>}
        {latest.splits.map(s => !latest.can_confirm && latest.splits.length === 1
          ? <div key={s.id}>「{s.title}」今天 {s.first} 分，明天 {s.later} 分</div>
          : <label className="check" key={s.id}>
          <input type="radio" name="adjust" disabled={busy} checked={s.id === split?.id} onChange={() => setPart(s.id)} />
          分两天做「{s.title}」 · 今天 {s.first} 分，明天 {s.later} 分
        </label>)}
        {split && <small>仍是同一条待办。{open.length > 1 && '其他待办都留在今天。'}</small>}
      </div>}
      <div className="adjust-columns adjust-measures" aria-live="polite">
        {latest && <>
          <DayLoad when="今天" before={latest.today_before} used={split ? latest.remaining : latest.today_after} limit={latest.remaining} />
          <DayLoad when="明天" before={latest.tomorrow_before} used={split ? split.tomorrow_after : latest.tomorrow_after} limit={latest.tomorrow_limit} />
        </>}
      </div>
      {latest?.untimed > 0 && <p className="muted">两天内有 {latest.untimed} 条未估时待办，保留原日，未扣减分钟。</p>}
      {latest?.conflicts.length > 0 && !stale && open.some(row => !row.reserve_date) && <div className="adjust-fixes">
        <strong>{split ? '也可直接改时长或日期' : '可单独修改待办'}</strong>
        <small>将退出本次预览。修改预计用时会保留原估，不会自动安排余下部分。</small>
        {open.filter(row => !row.reserve_date).map(row => <button type="button" key={row.id} className="text-button" disabled={busy}
          onClick={() => { close(); edit(row) }}>修改「{row.title}」的时长或日期</button>)}
      </div>}
      <small className="muted">可展开每项临时锁定、提高优先级或指定前置步骤。锁定和前置步骤只在本次生效。</small>
      {open.map(row => {
        const item = proposals.get(row.id)
        const splitting = split && split.id === row.id
        const move = item?.move && !split
        const rule = rules[row.id] || {}
        const fixed = item?.fixed && !['手动锁定', '锁定项的前置步骤'].includes(item.fixed)
        return <details key={row.id} className="adjust-row" onToggle={event => {
          const show = event.currentTarget.open
          setExpanded(previous => ({ ...previous, [row.id]: show }))
        }}>
          <summary>
            <span>{row.title}</span>
            <span className={'badge' + (move ? ' warn' : ' primary')}>
              {splitting ? '今天' : item ? move ? '顺延' : '保留' : '待核对'} · {splitting ? split.first : row.minutes || '未估时'}{row.minutes > 0 && ' 分'}
            </span>
            <small>{splitting ? '明天预留 ' + split.later + ' 分钟' : split && item?.move ? '留在今天' : item?.reason || '等待核对'}{item?.due && ' · 截止 ' + item.due}
              {rule.after && ' · 在“' + current.get(rule.after)?.title + '”之后'}</small>
          </summary>
          {expanded[row.id] && <div className="row">
            {item && <small className="adjust-evidence muted">{item.history
              ? <>近 8 周，同目标的同名待办有 {item.history.days} 天记录了用时。按天取中位数，最近三个有记录的日期为
                {' '}{item.history.recent.join('、')} 分钟，全部样本的中位数为 {item.history.typical} 分钟。</>
              : '同目标的同名待办近 8 周用时记录不足 3 天，暂无参考。'}
              {row.minutes > 0 ? ' 本次按当前估时 ' + row.minutes + ' 分钟安排。' : ' 本次未估时。'}
            </small>}
            <label className="check"><input type="checkbox" disabled={busy || !!fixed}
              checked={!!rule.locked || !!fixed} onChange={e => setRule(row.id, { locked: e.target.checked })} />{item?.fixed === '今日重点' ? '重点留在今天，可分段' : '锁定今天'}</label>
            <label className="check"><input type="checkbox" disabled={busy || !!fixed}
              checked={!!rule.preferred} onChange={e => setRule(row.id, { preferred: e.target.checked })} />优先保留</label>
            <label className="field grow">前置步骤
              <select disabled={busy} value={rule.after || ''} onChange={e => setRule(row.id, { after: Number(e.target.value) || null })}>
                <option value="">不指定</option>
                {open.filter(a => a.id !== row.id).map(a => <option value={a.id} key={a.id}>{a.title}</option>)}
              </select>
            </label>
          </div>}
        </details>
      })}
    </div>
    {error && <div className="notice error" role="alert">{error}
      <button className="text-button" onClick={() => setRetry(n => n + 1)}>重新计算</button></div>}
    <div className="section-heading plan-confirm">
      <span role="status" className={(!split && latest?.conflicts.length) || !ready ? 'adjust-alert' : ''}>{hint}</span>
      <div className="row">
        <button className="ghost" disabled={busy} onClick={close}>取消</button>
        <button disabled={busy || stale || !choice} onClick={confirm}>{busy ? '正在调整…' : split ? '确认分两天做' : '确认调整'}</button>
      </div>
    </div>
  </Overlay>
}

export default function TimeAdjustment({ data, reload, setNotice, busy, edit }) {
  const [view, setView] = useState(null)
  const history = () => setView('history')
  const close = () => setView(null)
  function applied(receipt) {
    close()
    const message = receipt.kind === 'schedule'
      ? (receipt.replayed ? '本批已保存，' : '') + '已添加 ' + receipt.created + ' 条待办。' : receipt.source_title
    setNotice({ text: <>{receipt.undone_at ? '本批已撤销。' : message}
      <button className="text-button" onClick={history}>查看与撤销</button></> })
    reload()
  }
  return <>
    <button type="button" disabled={busy} className="ghost" onClick={() => setView('add')}>添加未排任务</button>
    <button type="button" disabled={busy || !data.actions.some(a => a.status === 'open')}
      className="ghost" onClick={() => setView('preview')}>重新安排</button>
    <button type="button" className="text-button" onClick={history}>调整记录</button>
    {view === 'add' && <DailyProposal close={close} applied={applied} />}
    {view === 'preview' && <Adjustment data={data} close={close} applied={applied} edit={edit} />}
    {view === 'history' && <PlanHistory adjustments close={close} refresh={() => { setNotice(null); reload() }} />}
  </>
}
