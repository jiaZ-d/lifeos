import React, { useEffect, useLayoutEffect, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { api } from '../api.js'
import ReservedStep from '../components/ReservedStep.jsx'
import ActualTime from '../components/ActualTime.jsx'
import WorkHistory from '../components/WorkHistory.jsx'
import WaitingAction, { WaitingDialog } from '../components/WaitingAction.jsx'
import ActionEditor from '../components/ActionEditor.jsx'
import { OfflineCapture } from '../components/LocalInbox.jsx'
import QuickCapture from '../components/QuickCapture.jsx'
import TodayFocus from '../components/TodayFocus.jsx'
import FocusTimer, { StartTimer } from '../components/FocusTimer.jsx'
import WeekFocus from '../components/WeekFocus.jsx'
import PlanBudget from '../components/PlanBudget.jsx'
import { Page } from '../components/Page.jsx'
import { ConfirmModal, MenuItem, MoreMenu, Overlay, useReturnFocus } from '../components/Modal.jsx'
import { Icon } from '../components/Icon.jsx'
import { Markdown } from '../components/Markdown.jsx'
import { Stat } from '../components/Stat.jsx'
import { GrowthPicker } from '../components/GrowthPicker.jsx'
import { Callout, EmptyState, Loading, Notice } from '../components/Feedback.jsx'
import { Check } from '../components/Field.jsx'
import { formatDateCN, summaryBody, summarySchedule } from '../lib/format.js'
import { RECURRENCE_CN } from '../lib/parse.js'
import { useCompact } from '../lib/useCompact.js'

export default function Today() {
  const compact = useCompact()
  const [planView, setPlanView] = useState(null)
  const [waiting, setWaiting] = useState(null)
  const [data, setData] = useState(null)
  const { hash } = useLocation()
  const date = data?.date
  const target = /^#today-action-([1-9]\d*)$/.exec(hash)?.[1]
  useLayoutEffect(() => {
    if (!date || !target) return
    const row = document.getElementById(hash.slice(1))
    row?.focus({ preventScroll: true })
    row?.scrollIntoView({ block: 'center' })
  }, [hash, date, target])
  const [growth, setGrowth] = useState(null)
  const [focus, setFocus] = useState(undefined)
  const [retry, setRetry] = useState(0)
  const focusReady = Boolean(focus)
  useLayoutEffect(() => {
    if (hash !== '#week-focus' || !focusReady) return
    const section = document.getElementById('week-focus')
    section?.focus({ preventScroll: true })
    section?.scrollIntoView({ block: 'start' })
  }, [hash, focusReady])
  useEffect(() => {
    if (!data) return
    let active = true
    api.get('/api/today/focus').then(result => { if (active) setFocus(result) })
      .catch(() => { if (active) setFocus(null) })
    return () => { active = false }
  }, [data, retry])
  const [autoReview, setAutoReview] = useState(false)
  const [summarySource, setSummarySource] = useState(null)
  const [summary, setSummary] = useState('')
  const [notice, setNotice] = useState(null) // { text, error? }
  const [busy, setBusy] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [dismissedPlanDay, setDismissedPlanDay] = useState(null)
  const planIds = data?.undoable_plan_ids ?? data?.auto_plan?.created ?? []
  const [onboardingOpen, setOnboardingOpen] = useState(true)
  const [confirm, setConfirm] = useState(null) // { kind: 'delete' | 'giveup' | 'batch-debt', item? }
  const [reserved, setReserved] = useState(null)
  const [reopening, setReopening] = useState(null)
  const [adjusting, setAdjusting] = useState(null)
  const adjust = item => setAdjusting({ item, smaller: true })
  const edit = item => setAdjusting({ item })
  const [summaryError, setSummaryError] = useState('')
  const [summaryRetry, setSummaryRetry] = useState(0)
  const [selectedDebts, setSelectedDebts] = useState(() => new Map())
  const [debtNotice, setDebtNotice] = useState(null)
  const [notificationsEnabled, setNotificationsEnabled] = useState(
    () => 'Notification' in window && Notification.permission === 'granted',
  )

  const load = async () => {
    const today = await api.get('/api/today')
    setData(today)
    setDebtNotice(null)
    // Keep only unchanged items that are still awaiting a decision.
    setSelectedDebts(previous => {
      if (!previous.size) return previous
      return new Map(today.debts.filter(d => previous.get(d.id) === d.version).map(d => [d.id, d.version]))
    })
    setLoadError('')
  }

  useEffect(() => {
    if (!data) return
    let active = true
    api.get('/api/growth').then(level => { if (active) setGrowth(level) }).catch(() => {})
    return () => { active = false }
  }, [data?.date, data?.summary.done])

  useEffect(() => {
    if (!data) return
    let active = true
    api.get('/api/llm/daily-summary').then(saved => {
      if (!active) return
      setSummaryError('')
      setAutoReview(saved.auto_ai_review)
      setSummarySource(saved.source)
      setSummary(saved.exists ? saved.summary : '')
    }).catch(error => { if (active) setSummaryError(error.message) })
    return () => { active = false }
  }, [data?.date, summaryRetry])

  const initialLoad = () => {
    setLoadError('')
    load().catch((error) => setLoadError(error.message))
  }
  useEffect(() => { initialLoad() }, [])

  // 20:00 后的第一次检查就提醒（而不是只盯着 20:00 这一分钟）
  useEffect(() => {
    if (!data || !notificationsEnabled) return undefined
    const tick = () => {
      const now = new Date()
      const key = 'lifeos_todo_reminder'
      const remaining = data.summary.total - data.summary.done
      if (now.getHours() >= 20 && remaining > 0 && sessionStorage.getItem(key) !== data.date) {
        new Notification('LifeOS 待办提醒', { body: `今天还有 ${remaining} 条待办未完成` })
        sessionStorage.setItem(key, data.date)
      }
    }
    tick()
    const timer = setInterval(tick, 60_000)
    return () => clearInterval(timer)
  }, [data, notificationsEnabled])

  const run = async (operation, feedback) => {
    setBusy(true)
    setNotice(null)
    try {
      // 有些操作会返回字符串提示（如快捷语法指定了明天）；其余返回值一律忽略
      const text = await operation()
      try {
        await load()
      } catch {
        setNotice({ text: <>已保存，列表尚未更新。<button className="text-button" onClick={initialLoad}>刷新待办</button></> })
        return
      }
      if (typeof text === 'string' && text) setNotice({ text })
      else if (feedback) setNotice({ text: feedback })
    } catch (error) {
      setNotice({ text: error.message, error: true })
    } finally {
      setBusy(false)
    }
  }

  const refreshDebts = async (deleted) => {
    setBusy(true)
    try {
      await load()
      if (deleted) setDebtNotice({ text: `已删除 ${deleted} 条待办。` })
    } catch {
      setDebtNotice({ error: true, text: deleted
        ? `已删除 ${deleted} 条待办，列表尚未更新。` : '暂时无法刷新，请检查与本机服务的连接。' })
    } finally {
      setBusy(false)
    }
  }

  const deleteDebts = async selection => {
    setBusy(true)
    setDebtNotice(null)
    try {
      const result = await api.post('/api/actions/batch-delete', {
        ids: [...selection.keys()], debt_versions: Object.fromEntries(selection),
      })
      setSelectedDebts(new Map())
      await refreshDebts(result.deleted)
    } catch (error) {
      setDebtNotice({ error: true, text: error.status && error.status < 500
        ? error.message : '暂时无法确认删除结果，请刷新列表核对。' })
    } finally {
      setBusy(false)
    }
  }

  const toggleAction = action => {
    if (action.reserve_date) return setReserved(action)
    if (action.actual_minutes != null) return setReopening(action)
    return run(() => api.post('/api/actions/' + action.id + (action.status === 'done' ? '/reopen' : '/complete')))
  }

  const undoAutoPlan = () => run(async () => {
    const result = await api.post('/api/today/auto-plan/undo', { action_ids: planIds })
    return result.removed ? `已撤销 ${result.removed} 条自动排程待办。` : '待办已变更，没有可撤销的排程。'
  })

  const askNotify = async () => {
    try {
      if (!('Notification' in window)) throw new Error('当前浏览器不支持通知')
      const permission = await Notification.requestPermission()
      setNotificationsEnabled(permission === 'granted')
      setNotice({ text: permission === 'granted'
        ? '已允许通知。保持今日页面打开，今晚 20:00 之后会提醒未完成的待办。'
        : '浏览器尚未允许通知。' })
    } catch (error) {
      setNotice({ text: error.message, error: true })
    }
  }

  const giveup = confirm?.kind === 'giveup'

  if (loadError) return (
    <Page title="今日">
      <div className="card">
        <EmptyState title="今日待办加载失败" action={
          <button type="button" className="ghost" onClick={initialLoad}>重试</button>}>
          {loadError}
        </EmptyState>
        <OfflineCapture />
      </div>
    </Page>
  )
  if (!data) return <Page title="今日"><Loading label="正在加载今日待办…" /></Page>

  const { actions, debts, summary: counts, waiting_due: due = [] } = data
  const refreshed = text => {
    setNotice({ text })
    initialLoad()
  }
  const chosen = actions.findIndex(a => a.id === focus?.intention?.action_id && a.status === 'open')
  const firstOpenIndex = chosen >= 0 ? chosen : actions.findIndex(action => action.status === 'open')
  const progress = counts.total ? counts.done / counts.total * 100 : 0
  const isNewAccount = growth && growth.configured === false && growth.points === 0

  const weeklyFocus = <WeekFocus day={data.date} focus={focus} actions={actions} timer={data.timer}
    busy={busy} run={run} edit={edit} toggleAction={toggleAction} onSaved={intention => {
      setFocus(current => ({ ...current, intention }))
      initialLoad()
    }} />
  const canPlan = focus !== undefined && focus?.has_plan_tasks !== false
  const historyIcon = compact && canPlan
  const planTools = (
    <div className="row today-controls">
      {canPlan && <button type="button" disabled={busy} className={compact ? 'text-button' : 'ghost'}
        onClick={() => setPlanView('add')}>从计划挑选</button>}
      <button type="button" className={historyIcon ? 'icon-button' : 'text-button'}
        aria-label="调整记录" title="调整记录" onClick={() => setPlanView('history')}>
        {historyIcon ? <Icon name="history" /> : '调整记录'}
      </button>
    </div>
  )

  return (
    <div className="today-page">
      <Page title="今日工作台" desc={formatDateCN(data.date)} actions={
        <>
        <Link className="btn ghost agenda-shortcut" to="/agenda"><Icon name="calendar" />待办安排</Link>
        <button type="button" className="ghost" aria-label="待办提醒" title="待办提醒" onClick={askNotify}>
          <Icon name="bell" />{!compact && '待办提醒'}
        </button>
        </>
      }>
      <Notice notice={notice} />
      {target && !actions.some(a => String(a.id) === target) &&
        <div className="notice" role="status" tabIndex={-1} id={hash.slice(1)}>
          这条待办已不在今日列表中。<Link className="inline-link" to={'/agenda?action=' + target}>查看安排 →</Link>
        </div>}
      {focus?.intention && weeklyFocus}
      {planView && <PlanningDialog data={data} reload={initialLoad} setNotice={setNotice}
        view={planView} setView={setPlanView} edit={edit} />}
      {waiting && <WaitingDialog item={waiting} today={data.date} close={() => setWaiting(null)} onSaved={refreshed} />}

      <section className="card summary" aria-label="今日进度">
        <Stat className="summary-main" label="今日完成" value={counts.done} total={counts.total}>
          <progress value={progress} max="100" aria-label="今日待办完成比例" />
        </Stat>
        <div className="stat-grid">
          <Stat label="已记录用时" value={counts.actual_minutes ?? '—'} unit="分钟" />
          <Stat label="待决定" value={debts.length} unit="条" />
        </div>
        <div className="today-budget">
          {data.budget && <PlanBudget key={JSON.stringify([data.date, data.budget, actions.map(a => a.id)])}
            budget={data.budget} recommendation={data.recommendation} busy={busy} run={run} />}
          {firstOpenIndex >= 0 && <button type="button" disabled={busy} className="text-button"
            onClick={() => setPlanView('preview')}>重新安排</button>}
        </div>
        {growth && growth.configured !== false && <div className="summary-aside growth-now">
          <div className="t">
            <span className="title">{growth.title}</span>
            {growth.streak_days > 0 && <span className="streak"><Icon name="flame" size={14} />连续 {growth.streak_days} 天</span>}
          </div>
          {growth.next_points != null && <>
            <div className="progress" role="img" aria-label={`距下一等级还差 ${(growth.next_points - growth.points).toLocaleString()} ${growth.points_label}`}>
              <div style={{ width: `${Math.min(100, growth.points / growth.next_points * 100)}%` }} />
            </div>
            <div className="meta">
              <span>{growth.points.toLocaleString()} / {growth.next_points.toLocaleString()} {growth.points_label}</span>
              <span>今日 {growth.today_points} / {growth.daily_cap} 点</span>
            </div>
          </>}
          {growth.next_points == null && <div className="meta"><span>{growth.points.toLocaleString()} {growth.points_label} · 已到最高称号</span><span>今日 {growth.today_points} / {growth.daily_cap} 点</span></div>}
          <Link to="/settings#growth">成长等级设置 →</Link>
        </div>}
      </section>

      {planIds.length > 0 && dismissedPlanDay !== data.date && (
        <Callout tone="warn" icon="sparkle" actions={<>
          <button type="button" disabled={busy} onClick={undoAutoPlan}><Icon name="undo" />撤销</button>
          <button type="button" className="icon-button" aria-label="知道了" onClick={() => setDismissedPlanDay(data.date)}>
            <Icon name="close" />
          </button>
        </>}>
          今日有 {planIds.length} 条自动排程待办可撤销。已修改或完成的待办会保留。<Link className="inline-link" to="/goals?manage=auto">管理授权 →</Link>
        </Callout>
      )}

      <div className="today-grid">
        <section className="card task-list" aria-label="今日待办">
          {data.timer && <FocusTimer timer={data.timer} busy={busy} reload={load} run={run} />}
          <QuickCapture reload={initialLoad} today={data.date} goals={focus?.active} busy={busy} run={run} tools={planTools} />
          {due.length > 0 && <div className="panel-soft waiting-due">
            <strong>等待事项到期提醒 · {due.length} 条</strong>
            {due.slice(0, 3).map(entry => <div key={entry.id} className="row">
              <span className="grow">{entry.title}{entry.wait_reason && <small>{entry.wait_reason}</small>}</span>
              <WaitingAction item={entry} today={data.date} disabled={busy} resume onSaved={refreshed} />
              <WaitingAction item={entry} today={data.date} disabled={busy} onSaved={refreshed} />
            </div>)}
            <Link to="/agenda?scope=waiting">查看等待中 →</Link>
          </div>}
          {actions.map((action, index) => (
            <TodayAction key={action.id} action={action} compact={compact} busy={busy} timer={data.timer}
              priority={index === firstOpenIndex ? (chosen >= 0 ? '今日重点' : '下一步') : null}
              planned={planIds.includes(action.id)} run={run} onSaved={initialLoad}
              toggle={toggleAction} edit={edit} adjust={adjust} wait={setWaiting}
              remove={item => setConfirm({ kind: 'delete', item })} />
          ))}
          {!actions.length && <EmptyState title="今天还没有待办。">
            <Link to="/goals">从一个目标开始 →</Link>
          </EmptyState>}
        </section>

        <div className="today-aside stack">
          {!focus?.intention && weeklyFocus}
          <TodayFocus data={focus} retry={() => setRetry(n => n + 1)} />
          {isNewAccount && onboardingOpen && growth && (
            <details className="card onboarding-card">
              <summary>选择成长称号（可选）</summary>
              <p className="muted">每完成一条待办得 10 点，每天最多 30 点。也可以稍后在设置里挑选。</p>
              <GrowthPicker growth={growth} onboarding
                onSaved={result => { setGrowth(result); setOnboardingOpen(false) }}
                onDismiss={() => setOnboardingOpen(false)} />
            </details>
          )}
          <section className="card">
            <div className="section-heading">
              <h2>今日小结 {summary && <span className="badge">
                {({ ai: 'AI 生成', edited: '已编辑', local: '本地生成' })[summarySource] || '历史版本'}
              </span>}</h2>
              <button type="button" className="ghost" disabled={busy || !!summaryError}
                onClick={() => run(async () => {
                  await api.post('/api/llm/daily-summary', { force_refresh: true })
                  setSummaryRetry(n => n + 1)
                })}>
                <Icon name="sparkle" />AI 生成
              </button>
            </div>
            {summaryError ? <div className="notice error" role="alert">小结暂时无法读取。{summaryError}
              <button type="button" className="text-button" onClick={() => setSummaryRetry(n => n + 1)}>重试小结</button>
            </div> : <>
            <Check label="每日自动 AI 复盘" checked={autoReview} disabled={busy}
              onChange={(event) => {
                const enabled = event.target.checked
                setAutoReview(enabled)
                run(async () => {
                  try {
                    await api.put('/api/llm/auto-review', { enabled })
                  } catch (error) {
                    setAutoReview(!enabled)
                    throw error
                  }
                })
              }} />
            <p className="muted">启用后会向配置的模型发送允许 AI 使用的记录、待办及重点目标进度。模型不可用时使用本地小结。</p>
            <Link to="/goals">查看目标偏差与行动建议 →</Link>
            {summary
              ? <Markdown content={summaryBody(summary)} />
              : <p className="muted">{summarySchedule(data.summary_schedule)}</p>}
            </>}
          </section>
          {!debts.length && <Notice notice={debtNotice} />}
          {debts.length > 0 && <section className="card">
            <div className="section-heading">
              <h2>待决定</h2>
              <div className="row">
                <Check label="全选" disabled={busy} checked={selectedDebts.size === debts.length}
                  onChange={e => setSelectedDebts(new Map(e.target.checked ? debts.map(d => [d.id, d.version]) : []))} />
                <button type="button" className="text-button destructive" disabled={!selectedDebts.size || busy}
                  onClick={() => setConfirm({ kind: 'batch-debt', selection: selectedDebts })}>
                  删除所选{selectedDebts.size ? `（${selectedDebts.size}）` : ''}
                </button>
              </div>
            </div>
            {debtNotice && <Notice notice={debtNotice}>
              {debtNotice.error && <button type="button" className="text-button" disabled={busy}
                onClick={() => refreshDebts()}>刷新列表</button>}
            </Notice>}
            {debts.map((debt) => <div className="debt-item" key={debt.id}>
              <div className="row">
                <input type="checkbox" aria-label={`选择欠账：${debt.title}`}
                  disabled={busy} checked={selectedDebts.has(debt.id)}
                  onChange={e => {
                    const next = new Map(selectedDebts)
                    if (e.target.checked) next.set(debt.id, debt.version)
                    else next.delete(debt.id)
                    setSelectedDebts(next)
                  }} />
                <strong>{debt.title}</strong>
                <span className="muted">已顺延 {debt.postpone_count} 次</span>
              </div>
              <div className="row">
                <button type="button" className="text-button" disabled={busy}
                  onClick={() => run(() => api.post(`/api/actions/${debt.id}/debt/do`))}>今天做</button>
                <WaitingAction item={debt} today={data.date} disabled={busy} resume onSaved={refreshed} />
                <WaitingAction item={debt} today={data.date} disabled={busy} onSaved={refreshed} />
                <button type="button" className="text-button" disabled={busy} onClick={() => adjust(debt)}>调整这一步</button>
                <button type="button" className="text-button destructive" disabled={busy}
                  onClick={() => setConfirm({ kind: 'giveup', item: debt })}>放弃</button>
              </div>
            </div>)}
          </section>}
        </div>
      </div>

      {reserved && <ReservedStep item={reserved} onClose={() => setReserved(null)}
        onSaved={text => { setReserved(null); refreshed(text) }} />}
      {adjusting && <ActionEditor {...adjusting} today={data.date} timing={adjusting.item.id === data.timer?.action_id}
        focus={adjusting.item.id === focus?.intention?.action_id} onClose={() => setAdjusting(null)}
        onSaved={item => {
          setAdjusting(null)
          setNotice({ text: item.date === data.date ? '待办已更新。' : <>已改到 {item.date}。 <Link to={'/agenda?action=' + item.id}>查看安排</Link></> })
          initialLoad()
        }} />}
      <ConfirmModal open={Boolean(reopening)} title="撤销完成？"
        body={'撤销后会保留已记录的 ' + reopening?.actual_minutes + ' 分钟，待办可继续计时。'}
        confirm="撤销完成" busy={busy} onCancel={() => setReopening(null)}
        onConfirm={() => {
          setReopening(null)
          run(() => api.post('/api/actions/' + reopening.id + '/reopen'))
        }} />
      <ConfirmModal open={Boolean(confirm)} title={
        confirm?.kind === 'batch-debt' ? '删除所选待办？'
          : giveup ? '放弃这条欠账？' : '删除这条待办？'
      }
        body={confirm?.kind === 'batch-debt'
          ? `将永久删除所选的 ${confirm.selection.size} 条待办及其分段用时和续做提示，不计入已放弃统计。此操作不可恢复。`
          : confirm?.item.title + (confirm?.kind === 'delete' && confirm.item.recorded_minutes ? '。分段用时和续做提示也会删除。' : '')}
        confirm={confirm?.kind === 'batch-debt' ? '删除' : giveup ? '放弃' : '删除'} danger busy={busy}
        onConfirm={async () => {
          const current = confirm
          if (current.kind === 'batch-debt') await deleteDebts(current.selection)
          else await run(() => giveup
            ? api.post(`/api/actions/${current.item.id}/debt/giveup`)
            : api.del(`/api/actions/${current.item.id}`))
          setConfirm(null)
        }}
        onCancel={() => setConfirm(null)} />
      </Page>
    </div>
  )
}

// The editor and plan history are only needed after a planning action.
// Keep the workspace and its drafts usable if a deployment interrupted loading.
// Cache only the component, so subsequent opens skip the loading dialog.
let loadedPanel
function PlanningDialog(props) {
  const [Panel, setPanel] = useState(() => loadedPanel)
  useReturnFocus()
  useEffect(() => {
    if (Panel !== undefined) return
    let active = true
    import('../components/TimeAdjustment.jsx')
      .then(module => {
        loadedPanel = module.default
        if (active) setPanel(() => module.default)
      })
      .catch(() => { if (active) setPanel(null) })
    return () => { active = false }
  }, [Panel])
  if (Panel) return <Panel {...props} />
  const close = () => props.setView(null)
  return <Overlay onClose={close} labelledBy="plan-load-title">
    <h2 className="modal-title" id="plan-load-title">{Panel === null ? '无法打开计划' : '正在打开计划…'}</h2>
    {Panel === null && <p role="alert">请检查与本机服务的连接，刷新页面后重试。未提交任何更改。</p>}
    <div className="modal-actions"><button className="ghost" onClick={close}>取消</button></div>
  </Overlay>
}

function TodayAction({ action, compact, busy, timer, priority, planned, run, onSaved, toggle, edit, adjust, wait, remove }) {
  const open = action.status === 'open'
  const timing = timer?.action_id === action.id
  const meta = [
    open && !action.reserve_date && action.minutes > 0 && action.minutes + ' 分钟',
    action.goal_title, planned && '自动排程',
  ].filter(Boolean).join(' · ')
  const canAdjust = open && !action.reserve_date && action.postpone_count >= 2

  return <div id={'today-action-' + action.id} tabIndex={-1}
    className={['action-item', !open && 'done', priority && 'next-action'].filter(Boolean).join(' ')}>
    <div className="action-body">
      <label className="action-check">
        <input type="checkbox" checked={action.status === 'done'} disabled={busy || timing} onChange={() => toggle(action)} />
        <span className="action-copy">
          <span className="action-title">
            {priority && <span className="badge primary">{priority}</span>}
            <span className="title">{action.title}</span>
          </span>
          {meta && <span className="muted">{meta}</span>}
          {action.reserve_date && <small className="resume-note">今天 {action.minutes} 分钟 · 明天预留 {action.reserve_minutes} 分钟</small>}
          {action.resume_note && open && <small className="resume-note">接着做 · {action.resume_note}</small>}
          {action.session_only && action.task_id && <small className="muted">推进一次 · 任务需另行完成</small>}
          {action.postpone_count >= 2 && open &&
            <small className="muted">已顺延 {action.postpone_count} 次，本轮自动顺延 {action.rollover_count} 次</small>}
        </span>
      </label>
      {(canAdjust || action.review_goal_id || action.recurrence || (open && action.recorded_minutes > 0)) &&
        <div className="action-details">
          {canAdjust && <button type="button" className="text-button" onClick={() => adjust(action)} disabled={busy}>调整这一步</button>}
          {action.review_goal_id && <Link className="badge" to={'/goals?review=' + action.review_goal_id}>来自复盘</Link>}
          {action.recurrence && <span className="badge flame" title="完成后自动生成下一次">
            <Icon name="undo" size={12} />{RECURRENCE_CN[action.recurrence]}</span>}
          {open && action.recorded_minutes > 0 && <WorkHistory action={action} onSaved={onSaved} disabled={busy} />}
        </div>}
    </div>
    <div className="action-tools">
      {!open && <ActualTime action={action} disabled={busy} onSaved={onSaved} />}
      {open && !timer && <StartTimer action={action} busy={busy} run={run} />}
      {timing && <span className="badge primary">专注中</span>}
      {compact ? <MoreMenu label={'「' + action.title + '」的更多操作'}>
        {open && <MenuItem icon="edit" disabled={busy} onClick={() => edit(action)}>编辑待办</MenuItem>}
        {open && !timing && <MenuItem icon="timeline" disabled={busy} onClick={() => wait(action)}>等待</MenuItem>}
        <MenuItem icon="trash" danger disabled={busy || timing} onClick={() => remove(action)}>删除待办</MenuItem>
      </MoreMenu> : <>
        {open && <button type="button" className="icon-button" disabled={busy}
          aria-label={'编辑待办 · ' + action.title} title="改标题、时长或日期" onClick={() => edit(action)}>
          <Icon name="edit" />
        </button>}
        {open && !timing && <button type="button" className="text-button" aria-label={'等待 · ' + action.title}
          disabled={busy} onClick={() => wait(action)}>等待</button>}
        <button type="button" className="icon-button destructive" disabled={busy || timing}
          aria-label={'删除 ' + action.title} title="删除待办" onClick={() => remove(action)}>
          <Icon name="trash" />
        </button>
      </>}
    </div>
  </div>
}
