import React, { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { Icon } from './Icon.jsx'

// 页内弹窗：全站唯一的对话框写法（确认、输入、选择）。Escape 或点击遮罩取消，焦点留在弹窗内。
const FOCUSABLE = ':is(a[href], button, input:not([type="hidden"]), select, textarea, [tabindex]):not(:disabled, [tabindex="-1"])'

// Capture before React mounts an autoFocus input. A menu item is transient,
// so return to its trigger, or the next row when the action removed the row.
export function useReturnFocus() {
  const [origin] = useState(() => {
    const current = document.activeElement
    const trigger = current?.closest('.more-menu')?.querySelector('button[aria-haspopup]')
      || current?.closest('.kb-domain-menu-anchor')?.querySelector('button[aria-expanded]') || current
    const row = trigger?.closest('.action-item, .goal-row, .entry-item, .kcard')
    return { trigger, next: row?.nextElementSibling, previous: row?.previousElementSibling }
  })
  useEffect(() => () => {
    if (document.activeElement !== document.body || document.querySelector('[aria-modal="true"]')) return
    const { trigger, next, previous } = origin
    if (trigger?.isConnected && !trigger.disabled && trigger !== document.body) {
      trigger.focus({ preventScroll: true })
      return
    }
    const target = [next, previous].map(row => row?.isConnected && row.querySelector(FOCUSABLE)).find(Boolean)
    if (target) target.focus()
    else document.getElementById('main-content')?.focus({ preventScroll: true })
  }, [origin])
}

// Only an open dialog needs to follow the visible area above a software keyboard.
// Leave pinch zoom and document scrolling to the browser.
function useVisibleArea(card) {
  useLayoutEffect(() => {
    const viewport = window.visualViewport
    const panel = card.current
    if (!viewport || !panel) return
    const host = panel.parentElement
    let frame
    const update = () => {
      const reduced = viewport.scale === 1 && (viewport.height < innerHeight - 1 || viewport.offsetTop)
      host.style.setProperty('--visible-top', reduced ? viewport.offsetTop + 'px' : '')
      host.style.setProperty('--visible-height', reduced ? viewport.height + 'px' : '')
      const focused = document.activeElement
      if (reduced && panel.contains(focused)) {
        const field = focused.getBoundingClientRect()
        const scroll = focused.closest('.prompt-fields') || panel
        const area = scroll.getBoundingClientRect()
        if (field.bottom > area.bottom) scroll.scrollTop += field.bottom - area.bottom + 8
        else if (field.top < area.top) scroll.scrollTop -= area.top - field.top + 8
      }
    }
    const schedule = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(update)
    }
    update()
    viewport.addEventListener('resize', schedule)
    viewport.addEventListener('scroll', schedule)
    return () => {
      cancelAnimationFrame(frame)
      viewport.removeEventListener('resize', schedule)
      viewport.removeEventListener('scroll', schedule)
    }
  }, [card])
}

export function DialogFrame({ onClose, labelledBy, label, width, command, children }) {
  const card = useRef(null)
  useVisibleArea(card)
  const closeRef = useRef(onClose)
  closeRef.current = onClose
  useEffect(() => {
    const onKey = (event) => {
      if (event.key === 'Escape' && !event.isComposing && event.keyCode !== 229) closeRef.current()
      else if (event.key === 'Tab') {
        const items = Array.from(card.current?.querySelectorAll(FOCUSABLE) ?? []).filter(el => el.getClientRects().length)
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
    <div className={command ? 'modal-overlay cmd-overlay' : 'modal-overlay'} onMouseDown={(event) => { if (event.target === event.currentTarget) onClose() }}>
      <div className={command ? 'cmd-panel' : 'modal-card'} role="dialog" aria-modal="true"
        aria-labelledby={labelledBy} aria-label={label}
        style={{ width: `min(${width}px, 100%)` }} ref={card}>
        {children}
      </div>
    </div>
  )
}

export function Overlay({ width = 380, ...props }) {
  useReturnFocus()
  return <DialogFrame width={width} {...props} />
}

// Load infrequent dialogs on demand. A prepared panel opens synchronously,
// with the same focus/return path as a cold load. Never replay a failed action.
export function deferredDialog(load) {
  let ready
  const prepare = () => load().then(module => { ready = module; return module })

  function Dialog({ close, ...props }) {
    useReturnFocus()
    const [panel, setPanel] = useState(() => ready)
    useEffect(() => {
      if (panel !== undefined) return
      let active = true
      prepare().then(module => { if (active) setPanel(module) })
        .catch(() => { if (active) setPanel(false) })
      return () => { active = false }
    }, [panel])
    const Content = panel?.default
    if (Content) return <Content close={close} {...props} />
    return <DialogFrame label="加载操作面板" width={380} onClose={close}>
      {panel === false
        ? <p role="alert">暂时无法打开面板。内容已保留，请检查连接并刷新页面后重试。</p>
        : <p role="status">正在打开…</p>}
      <div className="modal-actions"><button type="button" className="ghost" onClick={close}>
        {panel === false ? '关闭' : '取消'}
      </button></div>
    </DialogFrame>
  }

  Dialog.prepare = () => {
    if (!ready && navigator.onLine) prepare().catch(() => {}) // Report errors only on explicit open.
  }
  return Dialog
}

export function ConfirmModal({ open, title, body, confirm = '确认', cancel = '取消', danger = false, busy = false, onConfirm, onCancel }) {
  const titleId = useId()
  const [pending, setPending] = useState(false)
  if (!open) return null
  const locked = busy || pending
  const submit = async () => {
    if (locked) return
    setPending(true)
    try { await onConfirm() } finally { setPending(false) }
  }
  return (
    <Overlay onClose={() => { if (!locked) onCancel() }} labelledBy={titleId}>
      <h2 id={titleId} className="modal-title">{title}</h2>
      {body && <p className="modal-body">{body}</p>}
      <div className="modal-actions">
        <button type="button" className="ghost" onClick={onCancel} disabled={locked}>{cancel}</button>
        <button type="button" className={danger ? 'danger' : ''} onClick={submit} disabled={locked}>{confirm}</button>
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
      <form className="prompt-form" onSubmit={submit}>
        <div className="prompt-fields form-stack">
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
        </div>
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
  const menu = useRef(null)
  const items = () => Array.from(menu.current?.querySelectorAll('button:not(:disabled)') || [])
  useLayoutEffect(() => {
    if (!open) return
    const button = trigger.current.getBoundingClientRect()
    const panel = menu.current
    const rect = panel.getBoundingClientRect()
    const below = innerHeight - button.bottom - 12
    const header = document.querySelector('.sidebar')?.getBoundingClientRect()
    const above = button.top - 12 - (header?.width >= document.documentElement.clientWidth - 1 ? header.bottom : 0)
    const up = below < rect.height && above > below
    panel.classList.toggle('opens-up', up)
    panel.style.maxHeight = Math.max(48, up ? above : below) + 'px'
    if (rect.left < 8) panel.style.right = (rect.left - 8) + 'px'
    items()[0]?.focus({ preventScroll: true })
  }, [open])
  useEffect(() => {
    if (!open) return undefined
    const onDown = (event) => { if (!root.current?.contains(event.target)) setOpen(false) }
    document.addEventListener('pointerdown', onDown)
    document.addEventListener('focusin', onDown)
    return () => {
      document.removeEventListener('pointerdown', onDown)
      document.removeEventListener('focusin', onDown)
    }
  }, [open])
  const close = () => {
    trigger.current?.focus({ preventScroll: true })
    setOpen(false)
  }
  const onKey = event => {
    if (event.key === 'Escape' && open) {
      event.stopPropagation()
      close()
    } else if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      event.preventDefault()
      if (!open) { setOpen(true); return }
      const rows = items()
      const index = rows.indexOf(document.activeElement)
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? rows.length - 1
        : (index + rows.length + (event.key === 'ArrowDown' ? 1 : -1)) % rows.length
      rows[next]?.focus()
    }
  }
  return (
    <div className="more-menu" ref={root} onKeyDown={onKey}>
      <button type="button" className="icon-button" aria-label={label} title={label}
        aria-haspopup="menu" aria-expanded={open} ref={trigger}
        onClick={() => setOpen((value) => !value)}>
        <Icon name="dots" />
      </button>
      {open && <div className="menu" role="menu" aria-label={label} ref={menu}
        onClick={e => { if (e.target.closest('button')) close() }}>{children}</div>}
    </div>
  )
}
