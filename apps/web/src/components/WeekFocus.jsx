import React, { useId, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api.js'
import { Overlay } from './Modal.jsx'

export function EditFocus({ day, intention, active, actions = [], mode, suggestedGoal, onSaved, onClose }) {
  const id = useId()
  const [outcome, setOutcome] = useState(intention?.outcome || suggestedGoal?.title || '')
  const [goal, setGoal] = useState(intention?.goal_id || suggestedGoal?.id || '')
  const [includeStep, setIncludeStep] = useState(Boolean(intention))
  const [pick, setPick] = useState(actions.find(a => a.id === intention?.action_id && a.status === 'open')?.id || '')
  const [title, setTitle] = useState('')
  const [minutes, setMinutes] = useState('15')
  const [result, setResult] = useState(intention?.result || '')
  const previous = intention?.steps || []
  const [kept, setKept] = useState(null)
  const same = intention?.outcome === outcome.trim() && (intention.goal_id || '') === goal
  const retained = kept || (same ? previous.map(step => step.id) : [])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const choices = actions.filter(a => a.status === 'open' && (a.linked_goal_id || '') === goal)
  const submit = async event => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError('')
    try {
      const body = { date: day, version: intention?.version || null }
      const focus = mode === 'step' ? await api.put('/api/today/focus', {
        ...body, goal_id: goal || null, outcome: outcome.trim(), keep_step_ids: retained,
        ...(!includeStep ? { outcome_only: true }
          : pick ? { action_id: pick } : { title: title.trim(), minutes: Number(minutes) }),
      }) : await api.put('/api/today/focus/result', { ...body, result: mode === 'reopen' ? null : result.trim() })
      await onSaved(focus)
    } catch (e) {
      setError(e.message)
      setBusy(false)
    }
  }
  return <Overlay onClose={() => !busy && onClose()} labelledBy={id} width={480}>
    <h2 className="modal-title" id={id}>
      {mode === 'step' ? includeStep ? '本周成果和今日重点' : '选定本周成果'
        : mode === 'reopen' ? '重新打开本周成果' : '确认本周成果'}
    </h2>
    <form className="form-stack focus-edit" onSubmit={submit}>
      {mode === 'step' ? <>
        <label className="field">这周要交付什么？
          <input required maxLength={256} placeholder="例如，完成一份借阅统计报告" value={outcome} onChange={e => setOutcome(e.target.value)} />
        </label>
        {(active.length > 0 || goal) && <label className="field">关联目标（可选）
          <select value={goal} onChange={e => { setGoal(Number(e.target.value) || ''); setPick('') }}>
            <option value="">仅本周，不关联长期目标</option>
            {goal && !active.some(g => g.id === goal) && <option value={goal}>原目标已结束或暂停</option>}
            {active.map(g => <option key={g.id} value={g.id}>{g.title}</option>)}
          </select>
        </label>}
        {!suggestedGoal && <label className="check">
          <input type="checkbox" checked={includeStep} onChange={e => setIncludeStep(e.target.checked)} />
          同时设为今日重点
        </label>}
        {includeStep && choices.length > 0 && <label className="field">选择今日待办
          <select value={pick} onChange={e => setPick(Number(e.target.value) || '')}>
            <option value="">新建一步</option>
            {choices.map(a => <option key={a.id} value={a.id}>{a.title}</option>)}
          </select>
        </label>}
        {includeStep && !pick && <div className="focus-inputs">
          <label className="field">今天先做哪一步？
            <input required maxLength={256} value={title} placeholder="核对借阅表中的重复项" onChange={e => setTitle(e.target.value)} />
          </label>
          <label className="field">预计分钟
            <input type="number" min="1" max="240" required value={minutes} onChange={e => setMinutes(e.target.value)} />
          </label>
        </div>}
        {previous.some(step => !includeStep || step.id !== pick) && <details className="outcome-choices" open={!same || undefined}>
          <summary>此前步骤 · 保留 {retained.filter(id => !includeStep || id !== pick).length} 步</summary>
          <small>勾选要计入本周成果的步骤。取消关联后，原待办和用时仍在。</small>
          {previous.filter(step => !includeStep || step.id !== pick).map(step => <label className="check" key={step.id}>
            <input type="checkbox" checked={retained.includes(step.id)} onChange={e =>
              setKept(e.target.checked ? [...retained, step.id] : retained.filter(id => id !== step.id))} />
            {step.title}
          </label>)}
        </details>}
        <small className="muted">{includeStep ? '已有同名待办会沿用其原时长。更换重点会保留原待办。'
          : '只保存本周成果，不新增待办。之后可以在「今日」选择下一步。'}</small>
      </> : mode === 'result' ? <>
        <strong>{intention.outcome}</strong>
        <label className="field">交付了什么？在哪里可以核对？
          <textarea required maxLength={500} placeholder="例如，已提交报告，核对清单存放在资料库。" value={result}
            onChange={e => setResult(e.target.value)} />
        </label>
        <small className="muted">写入本周回顾，不会自动完成其他待办。</small>
      </> : <p>将清除本周的交付说明，保留原来的重点和待办。确定要继续吗？</p>}
      {error && <p className="notice error" role="alert">{error}</p>}
      <div className="modal-actions">
        <button type="button" className="ghost" disabled={busy} onClick={onClose}>取消</button>
        <button disabled={busy || (mode === 'step' ? !outcome.trim() || (includeStep && !pick && !title.trim()) : mode === 'result' && !result.trim())}>
          {mode === 'step' ? includeStep ? '设为今日重点' : '保存本周成果' : mode === 'result' ? '确认交付' : '重新打开'}
        </button>
      </div>
    </form>
  </Overlay>
}

export default function WeekFocus({ focus, actions, day, onSaved, timer, busy, run, edit, toggleAction }) {
  const [mode, setMode] = useState(null)
  if (!focus) return null
  const current = focus.intention
  const task = actions.find(a => a.id === current?.action_id)
  const done = task?.status === 'done'
  return <section id="week-focus" tabIndex={-1} className="card weekly-focus" aria-label="本周成果">
    <div className="section-heading">
      <div className="focus-caption">
        {current ? <>
          <span className="badge primary">{current.result ? '本周已交付' : '本周成果'}</span>
          <h2>{current.outcome}</h2>
        </> : <><h2>本周成果</h2><p>这周最想完成哪件事？</p></>}
      </div>
      <div className="row">
        {current?.result
          ? <><Link className="inline-link" to="/stats?view=week&current=1">查看本周回顾 →</Link>
            <button className="text-button" onClick={() => setMode('reopen')}>重新打开成果</button></>
          : <>
            {current && <button className="text-button" onClick={() => setMode('result')}>确认本周成果</button>}
            <button className={!current || task ? 'ghost' : ''} onClick={() => setMode('step')}>
              {!current ? '选定本周成果' : !task || done ? '选择下一步' : '调整重点'}
            </button>
          </>}
      </div>
    </div>
    {current?.result ? <p>{current.result}</p>
      : task ? <div className="row focus-step">
        <span>{done ? '这一步已完成' : '今天先做'}</span>
        <strong>{task.title}</strong>
        {task.minutes > 0 && <span className="muted">{task.minutes} 分钟</span>}
        {!done && !timer && <button type="button" disabled={busy}
          onClick={() => run(() => api.post('/api/today/timer/start', { action_id: task.id }))}>{task.recorded_minutes ? '继续专注' : '开始专注'}</button>}
        {timer?.action_id === task.id && !timer.running && <button type="button" disabled={busy}
          onClick={() => run(() => api.post('/api/today/timer/resume', { version: timer.version }))}>恢复专注</button>}
        {task.reserve_date && <small className="resume-note">明天预留 {task.reserve_minutes} 分钟</small>}
        {!done && task.resume_note && <small className="resume-note">接着做 · {task.resume_note}</small>}
        {!done && task.id !== timer?.action_id && <button className="text-button" type="button" disabled={busy}
          onClick={() => toggleAction(task)}>{task.reserve_date ? '确认本段进展' : '完成这一步'}</button>}
        {!done && !task.reserve_date && <button className="text-button" type="button" disabled={busy} onClick={() => edit(task)}>改时长或日期</button>}
        <a className="inline-link" href={'#today-action-' + task.id}>查看待办 ↓</a>
      </div> : current && <p className="muted">还没有选定今天的一步。可以从现有待办中挑选。</p>}
    {mode && <EditFocus mode={mode} day={day} intention={current} actions={actions} active={focus.active}
      onClose={() => setMode(null)} onSaved={async next => { setMode(null); await onSaved(next) }} />}
  </section>
}
