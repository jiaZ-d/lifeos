import React, { useEffect, useId, useRef, useState } from 'react'
import { Icon } from './Icon.jsx'

// 页内弹窗：全站唯一的对话框写法（确认、输入、选择）。Escape 或点击遮罩取消，焦点留在弹窗内。
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

export function Overlay({ onClose, labelledBy, width = 380, children }) {
  const card = useRef(null)
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  useEffect(() => {
    const onKey = (event) => {
      if (event.key === 'Escape') closeRef.current()
      else if (event.key === 'Tab') {
        const items = Array.from(card.current?.querySelectorAll(FOCUSABLE) ?? [])
        if (!items.length) return
        const first = items[0]
        const last = items[items.length - 1]
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus() }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
      }
    }
    document.addEventListener('keydown', onKey)
    card.current?.querySelector(FOCUSABLE)?.focus()
    return () => document.removeEventListener('keydown', onKey)
  }, [])
  return (
    <div className="modal-overlay" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <div className="modal-card" role="dialog" aria-modal="true" aria-labelledby={labelledBy}
        style={{ width: `min(${width}px, 100%)` }} ref={card}>
        {children}
      </div>
    </div>
  )
}

export function ConfirmModal({ open, title, body, confirm = '确认', cancel = '取消', danger = false, busy = false, onConfirm, onCancel }) {
  const titleId = useId()
  if (!open) return null
  return (
    <Overlay onClose={onCancel} labelledBy={titleId}>
      <h2 id={titleId} className="modal-title">{title}</h2>
      {body && <p className="modal-body">{body}</p>}
      <div className="modal-actions">
        <button type="button" className="ghost" onClick={onCancel} disabled={busy}>{cancel}</button>
        <button type="button" className={danger ? 'danger' : ''} onClick={onConfirm} disabled={busy}>{confirm}</button>
      </div>
    </Overlay>
  )
}

// 输入或选择弹窗。onSubmit 可以是异步的：失败原因就地显示，成功后由调用方关闭。
// 传入 children 时渲染调用方自己的表单字段（提交不带值，字段状态由调用方自管）。
export function PromptModal({ open, title, description, label, placeholder, initial = '', type = 'text', options, selectLabel, confirm = '确认', danger = false, children, onSubmit, onClose }) {
  const titleId = useId()
  const [value, setValue] = useState(initial)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const custom = Boolean(children)
  useEffect(() => { if (open) { setValue(initial); setError('') } }, [open, initial])

  if (!open) return null
  const submit = async (event) => {
    event.preventDefault()
    const submitted = value.trim()
    if (pending || (!custom && !submitted)) return
    setPending(true)
    setError('')
    try {
      await onSubmit?.(custom ? undefined : submitted)
    } catch (failure) {
      setError(failure?.message || String(failure))
    } finally {
      setPending(false)
    }
  }
  return (
    <Overlay onClose={onClose} labelledBy={titleId}>
      <h2 id={titleId} className="modal-title">{title}</h2>
      {description && <p className="modal-body">{description}</p>}
      <form className="form-stack" onSubmit={submit}>
        {options ? (
          <label className="field">{selectLabel}
            <select autoFocus required value={value} disabled={pending}
              onChange={(event) => setValue(event.target.value)}>
              <option value="">请选择</option>
              {options.map((option) => <option key={option.id} value={option.id}>{option.label}</option>)}
            </select>
          </label>
        ) : custom ? children : (
          <label className="field">{label}
            <input autoFocus type={type} value={value} placeholder={placeholder} disabled={pending}
              maxLength={type === 'password' ? 32 : 128} autoComplete={type === 'password' ? 'off' : undefined}
              onChange={(event) => setValue(event.target.value)} />
          </label>
        )}
        {error && <div className="notice error" role="alert">{error}</div>}
        <div className="modal-actions">
          <button type="button" className="ghost" onClick={onClose} disabled={pending}>取消</button>
          <button type="submit" className={danger ? 'danger' : ''} disabled={pending || (!custom && !value.trim())}>
            {pending ? '处理中…' : confirm}
          </button>
        </div>
      </form>
    </Overlay>
  )
}

export function MenuItem({ icon, danger = false, children, ...rest }) {
  return (
    <button type="button" role="menuitem" className={danger ? 'destructive' : ''} {...rest}>
      {icon && <Icon name={icon} />}{children}
    </button>
  )
}

// 列表行的「···」菜单：点外部收起，Escape 收起并归还焦点。
export function MoreMenu({ label, children }) {
  const [open, setOpen] = useState(false)
  const root = useRef(null)
  const trigger = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    const onDown = (event) => { if (!root.current?.contains(event.target)) setOpen(false) }
    const onKey = (event) => {
      if (event.key === 'Escape') { setOpen(false); trigger.current?.focus() }
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])
  return (
    <div className="more-menu" ref={root}>
      <button type="button" className="icon-button" aria-label={label} title={label}
        aria-haspopup="true" aria-expanded={open} ref={trigger}
        onClick={() => setOpen((value) => !value)}>
        <Icon name="dots" />
      </button>
      {open && <div className="menu" role="menu" onClick={() => setOpen(false)}>{children}</div>}
    </div>
  )
}
