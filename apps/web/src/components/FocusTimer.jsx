import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import { ConfirmModal, PromptModal } from './Modal.jsx'
import DateInput from './DateInput.jsx'
import { localDate } from '../lib/format.js'

export function StartTimer({ action, busy, run }) {
  return <button className="text-button start-timer" type="button" disabled={busy}
    title={'开始计时 · ' + action.title} aria-label={'开始计时 · ' + action.title}
    onClick={() => run(() => api.post('/api/today/timer/start', { action_id: action.id }))}>{action.recorded_minutes ? '继续' : '计时'}</button>
}

function elapsedLabel(ms) {
  const seconds = Math.max(0, Math.floor(ms / 1000))
  const part = n => String(n).padStart(2, '0')
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60].map(part).join(':')
}

export default function FocusTimer({ timer, busy, reload, run }) {
  const [elapsed, setElapsed] = useState(timer.elapsed_ms)
  const [mode, setMode] = useState(null)
  const [minutes, setMinutes] = useState('')
  const [partial, setPartial] = useState(false)
  const [note, setNote] = useState('')
  const [remaining, setRemaining] = useState(null)
  const [resume, setResume] = useState('')
  const [day, setDay] = useState('')
  const today = localDate()
  const tomorrow = new Date()
  tomorrow.setDate(tomorrow.getDate() + 1)
  const [waiting, setWaiting] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    const received = Date.now()
    setError('')
    setElapsed(timer.elapsed_ms)
    if (!timer.running) return
    const handle = setInterval(() => setElapsed(timer.elapsed_ms + Date.now() - received), 1000)
    return () => clearInterval(handle)
  }, [timer])
  function change(operation) {
    return api.post('/api/today/timer/' + operation, { version: timer.version })
  }
  async function stop() {
    setWaiting(true)
    setError('')
    try {
      const paused = timer.running ? await change('pause') : timer
      setMinutes(String(Math.max(1, Math.min(1440, Math.round(paused.elapsed_ms / 60000)))))
      setPartial(!!paused.reserve_date)
      setRemaining(paused.reserve_minutes ?? null)
      setNote('')
      setResume(paused.reserve_date || today)
      setDay(today)
      setMode({ name: 'finish', timer: paused })
    } catch (e) {
      setError(e.message)
    } finally {
      setWaiting(false)
    }
  }
  async function refresh() {
    setWaiting(true)
    try {
      await reload()
    } catch (e) {
      setError(e.message)
    } finally {
      setWaiting(false)
    }
  }
  function close() {
    setMode(null)
    refresh()
  }
  const blocked = busy || waiting
  const nextEstimate = remaining ?? Math.max(0, (mode?.timer?.planned || 0) - Number(minutes))
  return <section className="panel-soft focus-clock" aria-label="专注计时">
    <div className="section-heading"><strong>{timer.title}</strong>
      <time role="timer">{elapsedLabel(mode?.timer?.elapsed_ms ?? elapsed)}</time>
    </div>
    <div className="row">
      <span className="muted">{timer.running && !mode?.timer ? '计时中' : '已暂停'}</span>
      <button type="button" className="ghost" disabled={blocked}
        onClick={() => run(() => change(timer.running ? 'pause' : 'resume'))}>{timer.running ? '暂停' : '继续计时'}</button>
      <button type="button" disabled={blocked} onClick={stop}>结束计时</button>
      <button type="button" className="text-button" disabled={blocked} onClick={() => setMode({ name: 'discard' })}>放弃计时</button>
    </div>
    <small className="muted">关闭页面后计时仍会继续。结束时核对实际用时，再决定是否完成。</small>
    {error && <p role="alert">{error} <button type="button" className="text-button" disabled={blocked} onClick={refresh}>刷新计时</button></p>}
    {mode?.name === 'finish' && <PromptModal open title="核对专注用时" description={timer.title}
      confirm={partial ? '保存这段用时' : '记录用时并完成'} onClose={close} onSubmit={async () => {
        const url = '/api/actions/' + timer.action_id
        if (partial) {
          await api.post(url + '/sessions', {
            timer_version: mode.timer.version, action_version: mode.timer.action_version, minutes: Number(minutes),
            remaining: Number(nextEstimate), resume_on: resume, note: note.trim() || null, day,
          })
        } else {
          await api.post(url + '/finish-timer', {
            version: mode.timer.version, minutes: Number(minutes), day, finish_all: !!mode.timer.reserve_date,
          })
        }
        close()
      }}>
      <label className="field">实际用时（分钟）
        <input type="number" required min={1} max={1440} step={1} value={minutes} onChange={e => setMinutes(e.target.value)} />
      </label>
      <small className="muted">已计时 {elapsedLabel(mode.timer.elapsed_ms)}，可扣除中断时间。
        {mode.timer.recorded_minutes > 0 && '此前已记 ' + mode.timer.recorded_minutes + ' 分钟。'}取消后保持暂停。</small>
      <label className="check"><input type="checkbox" checked={partial} onChange={e => setPartial(e.target.checked)} />
        稍后继续，保留未完成状态
      </label>
      {mode.timer.reserve_date && <small className="resume-note">{partial
        ? '已带入 ' + mode.timer.reserve_date + ' 预留的 ' + mode.timer.reserve_minutes + ' 分钟，可在下方调整。'
        : '将完成整条待办，释放明天的预留时间。'}</small>}
      {partial && <>
        <label className="field">下次从哪里继续？
          <input maxLength={256} value={note} placeholder="例如，从第 3 页开始核对" onChange={e => setNote(e.target.value)} />
        </label>
        <div className="resume-fields">
          <label className="field">继续日期
            <DateInput required min={today} value={resume} onChange={e => setResume(e.target.value)} />
          </label>
          <label className="field">还需几分钟？
            <input type="number" required min="0" max="240" value={nextEstimate} onChange={e => setRemaining(e.target.value)} />
          </label>
        </div>
        <div className="row">
          <button className="ghost" type="button" onClick={() => setResume(today)}>今天继续</button>
          <button className="ghost" type="button" onClick={() => setResume(localDate(tomorrow))}>明天继续</button>
        </div>
        <small className="muted">填 0 表示不限时。保存后可以为其他待办计时。续做提示仅保留在本机。</small>
      </>}
      <details className="session-day">
        <summary>计入 {day} 的用时</summary>
        <label className="field">投入日期<DateInput required max={today} value={day} onChange={e => setDay(e.target.value)} /></label>
      </details>
    </PromptModal>}
    <ConfirmModal open={mode?.name === 'discard'} title="放弃这次计时？" body="保留待办，不记录本次用时。"
      confirm="确认放弃" onCancel={() => setMode(null)} onConfirm={() => { setMode(null); run(() => change('discard')) }} />
  </section>
}
