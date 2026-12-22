import React, { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import ActualTime from '../components/ActualTime.jsx'
import PlanBudget from '../components/PlanBudget.jsx'
import { Page } from '../components/Page.jsx'
import { ConfirmModal, PromptModal } from '../components/Modal.jsx'
import { Icon } from '../components/Icon.jsx'
import { Markdown } from '../components/Markdown.jsx'
import { Stat } from '../components/Stat.jsx'
import { GrowthPicker } from '../components/GrowthPicker.jsx'
import { Callout, EmptyState, Loading, Notice } from '../components/Feedback.jsx'
import { Check } from '../components/Field.jsx'
import { MINUTES_OPTIONS, formatDateCN, localDate, summaryBody } from '../lib/format.js'
import { parseQuickInput, RECURRENCE_CN } from '../lib/parse.js'

export default function Today() {
  const [data, setData] = useState(null)
  const [growth, setGrowth] = useState(null)
  const [title, setTitle] = useState('')
  const [minutes, setMinutes] = useState(0)
  const [recurrence, setRecurrence] = useState('')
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
  const [reopening, setReopening] = useState(null)
  const [adjusting, setAdjusting] = useState(null)
  const adjust = item => setAdjusting({ ...item, minutes: Math.min(item.minutes || 15, 15) })
  const [selectedDebts, setSelectedDebts] = useState([])
  const [notificationsEnabled, setNotificationsEnabled] = useState(
    () => 'Notification' in window && Notification.permission === 'granted',
  )

  const load = async () => {
    const [today, saved, level] = await Promise.all([
      api.get('/api/today'),
      api.get('/api/llm/daily-summary'),
      api.get('/api/growth').catch(() => null),
    ])
    setData(today)
    setAutoReview(saved.auto_ai_review)
    setSummarySource(saved.source)
    setSummary(saved.exists ? saved.summary : '')
    setGrowth(level)
  }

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
      await load()
      if (typeof text === 'string' && text) setNotice({ text })
      else if (feedback) setNotice({ text: feedback })
    } catch (error) {
      setNotice({ text: error.message, error: true })
    } finally {
      setBusy(false)
    }
  }

  const add = (event) => {
    event.preventDefault()
    const parsed = parseQuickInput(title)
    if (!parsed.title) return
    const useMinutes = minutes || parsed.minutes || 0
    const useRecurrence = recurrence || parsed.recurrence || null
    const useDate = parsed.date
    run(async () => {
      await api.post('/api/actions', {
        title: parsed.title, minutes: useMinutes, recurrence: useRecurrence,
        ...(useDate && { date: useDate }),
      })
      setTitle('')
      setRecurrence('')
      if (useDate && useDate !== localDate()) return `已添加到 ${useDate} 的待办，可在当天查看。`
      return useRecurrence ? '已添加，完成后会自动生成下一次。' : undefined
    })
  }

  const autoPlanNow = () => run(async () => {
    const result = await api.post('/api/today/auto-plan')
    return result.created.length
      ? `已添加 ${result.created.length} 条待办${result.degraded ? '（本地模板）' : ''}`
      : result.skipped_budget ? '剩余预算不足。可调整每日时间预算，或手动添加待办。' : '暂无可加入今日的任务。'
  })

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
      </div>
    </Page>
  )
  if (!data) return <Page title="今日"><Loading label="正在加载今日待办…" /></Page>

  const { actions, debts, summary: counts } = data
  const firstOpenIndex = actions.findIndex((action) => action.status === 'open')
  const progress = counts.total ? counts.done / counts.total * 100 : 0
  const isNewAccount = growth && growth.configured === false && growth.points === 0

  return (
    <div className="today-page">
      <Page title="今日" desc={formatDateCN(data.date)} actions={
        <button type="button" className="ghost" onClick={askNotify}>
          <Icon name="bell" />待办提醒
        </button>
      }>
      <Notice notice={notice} />

      {isNewAccount && onboardingOpen && growth && (
        <section className="card onboarding-card" aria-labelledby="onboarding-title">
          <div className="section-heading">
            <h2 id="onboarding-title">选择一套成长称号</h2>
            <button type="button" className="icon-button" aria-label="关闭引导" onClick={() => setOnboardingOpen(false)}>
              <Icon name="close" />
            </button>
          </div>
          <p className="muted">每完成一条待办得 10 点，每天最多 30 点。选一套喜欢的称号记录成长，也可以稍后在设置里挑选。</p>
          <GrowthPicker growth={growth} onboarding
            onSaved={(result) => { setGrowth(result); setOnboardingOpen(false) }}
            onDismiss={() => setOnboardingOpen(false)} />
        </section>
      )}

      <section className="card summary" aria-label="今日进度">
        <Stat className="summary-main" label="今日完成" value={counts.done} total={counts.total}>
          <progress value={progress} max="100" aria-label="今日待办完成比例" />
        </Stat>
        <div className="stat-grid">
          <Stat label="已记录用时" value={counts.actual_minutes ?? '—'} unit="分钟" />
          <Stat label="待处理欠账" value={debts.length} unit="条" />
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
          今日有 {planIds.length} 条自动排程待办可撤销。系统优先安排未完成的周任务，撤销会保留你改过或完成过的待办。
        </Callout>
      )}

      <div className="today-grid">
        <section className="card">
          <div className="section-heading">
            <h2>待办</h2>
            <button type="button" className="ghost" disabled={busy} onClick={autoPlanNow}>从任务生成</button>
          </div>
          {data.budget && <PlanBudget key={JSON.stringify([data.date, data.budget, actions.map(a => a.id)])}
            budget={data.budget} recommendation={data.recommendation} busy={busy} run={run} />}
          <form className="action-form" onSubmit={add}>
            <input aria-label="待办名称" placeholder="接下来要做什么？（支持“明天 45分钟 每天”）" maxLength={256} value={title}
              onChange={(event) => setTitle(event.target.value)} />
            <select aria-label="预计用时" value={minutes} onChange={(event) => setMinutes(+event.target.value)}>
              <option value={0}>不限时</option>
              {MINUTES_OPTIONS.map((m) => <option key={m} value={m}>{m} 分钟</option>)}
            </select>
            <select aria-label="循环" value={recurrence} onChange={(event) => setRecurrence(event.target.value)}>
              <option value="">不重复</option>
              <option value="daily">每天</option>
              <option value="weekly">每周</option>
              <option value="monthly">每月</option>
            </select>
            <button disabled={busy || !title.trim()}>添加待办</button>
          </form>
          {actions.map((action, index) => (
            <div className={`action-item ${action.status === 'done' ? 'done' : ''}`} key={action.id}>
              <label className="action-check">
                <input type="checkbox" checked={action.status === 'done'} disabled={busy}
                  onChange={() => action.actual_minutes != null
                    ? setReopening(action)
                    : run(() => api.post(`/api/actions/${action.id}/${action.status === 'done' ? 'reopen' : 'complete'}`))} />
                <span className="action-copy">
                  <span className="title">{action.title}</span>
                  {action.postpone_count >= 2 && action.status === 'open' &&
                    <small className="muted">已顺延 {action.postpone_count} 次，建议先做最小的一步</small>}
                  {(action.goal_title || planIds.includes(action.id)) && <span className="muted">
                    {[planIds.includes(action.id) && '自动排程', action.goal_title].filter(Boolean).join(' · ')}
                  </span>}
                </span>
              </label>
              {action.postpone_count >= 2 && action.status === 'open' &&
                <button type="button" className="text-button" onClick={() => adjust(action)} disabled={busy}>调整这一步</button>}
              {action.review_goal_id && <Link className="badge" to={`/goals?review=${action.review_goal_id}`}>来自复盘</Link>}
              {action.recurrence && <span className="badge flame" title="完成后自动生成下一次"><Icon name="undo" size={12} />{RECURRENCE_CN[action.recurrence]}</span>}
              {index === firstOpenIndex && <span className="badge primary">下一步</span>}
              {action.status === 'done'
                ? <ActualTime action={action} disabled={busy} onSaved={initialLoad} />
                : action.minutes > 0 && <span className="muted">{action.minutes} 分钟</span>}
              <button type="button" className="icon-button destructive" disabled={busy}
                aria-label={`删除 ${action.title}`} title="删除待办"
                onClick={() => setConfirm({ kind: 'delete', item: action })}>
                <Icon name="trash" />
              </button>
            </div>
          ))}
          {!actions.length && <EmptyState title="今天还没有待办。">
            <Link to="/goals">从一个目标开始 →</Link>
          </EmptyState>}
        </section>

        <div className="today-aside stack">
          <section className="card">
            <div className="section-heading">
              <h2>今日小结 {summary && <span className="badge">
                {({ ai: 'AI 生成', edited: '已编辑', local: '本地生成' })[summarySource] || '历史版本'}
              </span>}</h2>
              <button type="button" className="ghost" disabled={busy}
                onClick={() => run(() => api.post('/api/llm/daily-summary', { force_refresh: true }))}>
                <Icon name="sparkle" />AI 生成
              </button>
            </div>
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
              : <p className="muted">每日 21:30 {autoReview ? '自动复盘' : '在本地生成小结'}，已有小结会保留。</p>}
          </section>
          {debts.length > 0 && <section className="card">
            <div className="section-heading">
              <h2>待处理欠账</h2>
              <div className="row">
                <Check label="全选" checked={selectedDebts.length === debts.length && debts.length > 0}
                  onChange={(e) => setSelectedDebts(e.target.checked ? debts.map((d) => d.id) : [])} />
                <button type="button" className="text-button destructive" disabled={!selectedDebts.length || busy}
                  onClick={() => setConfirm({ kind: 'batch-debt' })}>
                  删除所选{selectedDebts.length ? `（${selectedDebts.length}）` : ''}
                </button>
              </div>
            </div>
            {debts.map((debt) => <div className="debt-item" key={debt.id}>
              <div className="row">
                <input type="checkbox" aria-label={`选择欠账：${debt.title}`}
                  checked={selectedDebts.includes(debt.id)}
                  onChange={(e) => setSelectedDebts((ids) => e.target.checked
                    ? [...ids, debt.id] : ids.filter((id) => id !== debt.id))} />
                <strong>{debt.title}</strong>
                <span className="muted">已顺延 {debt.postpone_count} 次</span>
              </div>
              <div className="row">
                <button type="button" className="text-button" disabled={busy}
                  onClick={() => run(() => api.post(`/api/actions/${debt.id}/debt/do`))}>今天做</button>
                <button type="button" className="text-button" disabled={busy} onClick={() => adjust(debt)}>调整这一步</button>
                <button type="button" className="text-button destructive" disabled={busy}
                  onClick={() => setConfirm({ kind: 'giveup', item: debt })}>放弃</button>
              </div>
            </div>)}
          </section>}
        </div>
      </div>

      {adjusting && <PromptModal open title="调整这一步" confirm="保存调整"
        description="把待办改成一次能完成的小步骤。保存后保留目标关联和顺延记录。"
        onClose={() => setAdjusting(null)}
        onSubmit={async () => {
          if (!adjusting.title.trim()) throw new Error('请填写下一步')
          await api.put('/api/actions/' + adjusting.id, {
            title: adjusting.title.trim(), minutes: Number(adjusting.minutes),
          })
          setAdjusting(null)
          await load()
        }}>
        <label className="field">下一步
          <input required maxLength={256} value={adjusting.title}
            onChange={e => setAdjusting({ ...adjusting, title: e.target.value })} />
        </label>
        <label className="field">预计分钟数
          <input required type="number" min="1" max="240" value={adjusting.minutes}
            onChange={e => setAdjusting({ ...adjusting, minutes: e.target.value })} />
        </label>
      </PromptModal>}
      <ConfirmModal open={Boolean(reopening)} title="撤销完成？"
        body={'撤销后，这条待办记录的 ' + reopening?.actual_minutes + ' 分钟实际用时也会清除。'}
        confirm="撤销完成" busy={busy} onCancel={() => setReopening(null)}
        onConfirm={() => {
          setReopening(null)
          run(() => api.post('/api/actions/' + reopening.id + '/reopen'))
        }} />
      <ConfirmModal open={Boolean(confirm)} title={
        confirm?.kind === 'batch-debt' ? '删除所选欠账？'
          : giveup ? '放弃这条欠账？' : '删除这条待办？'
      }
        body={confirm?.kind === 'batch-debt'
          ? `将彻底删除 ${selectedDebts.length} 条欠账（不计入已放弃统计），不可恢复。`
          : confirm?.item.title}
        confirm={confirm?.kind === 'batch-debt' ? '删除' : giveup ? '放弃' : '删除'} danger busy={busy}
        onConfirm={() => {
          const current = confirm
          setConfirm(null)
          if (current.kind === 'batch-debt') {
            const ids = [...selectedDebts]
            setSelectedDebts([])
            run(async () => {
              const r = await api.post('/api/actions/batch-delete', { ids })
              return `已删除 ${r.deleted} 条欠账。`
            })
            return
          }
          run(() => giveup
            ? api.post(`/api/actions/${current.item.id}/debt/giveup`)
            : api.del(`/api/actions/${current.item.id}`))
        }}
        onCancel={() => setConfirm(null)} />
      </Page>
    </div>
  )
}
