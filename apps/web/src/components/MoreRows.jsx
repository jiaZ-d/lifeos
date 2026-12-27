import React, { useEffect, useLayoutEffect, useRef } from 'react'

// Offer a real button for keyboard use, retries and browsers without observers.
// At most one automatic attempt per cursor, even after an error or layout shift.
export default function MoreRows({ cursor, pending, error, onLoad, canAdvance, children }) {
  const button = useRef(null)
  const attempted = useRef(null)
  const active = useRef(false)
  const latest = useRef(null)
  useLayoutEffect(() => { latest.current = { onLoad, canAdvance } })

  const load = async () => {
    if (pending || active.current) return
    active.current = true
    attempted.current = cursor
    try { await latest.current.onLoad() }
    finally { active.current = false }
  }

  useEffect(() => {
    if (pending || error || attempted.current === cursor || !window.IntersectionObserver) return
    const target = button.current
    let timer
    const observer = new IntersectionObserver(([item]) => {
      clearTimeout(timer)
      if (!item.isIntersecting) return
      // Don't take the user past a report or start a request when just passing through.
      timer = setTimeout(() => {
        if (!target.isConnected || document.hidden || document.activeElement === target ||
            target.getBoundingClientRect().bottom <= 0 || latest.current.canAdvance?.() === false) return
        load()
      }, 100)
    }, { rootMargin: '0px 0px 480px 0px' })
    observer.observe(target)
    return () => { clearTimeout(timer); observer.disconnect() }
  }, [cursor, pending, error])

  return <div className="more-rows">
    {error && <span role="alert">{error}</span>}
    <button type="button" ref={button} className="ghost" disabled={pending} onClick={load}>
      {pending ? '正在加载…' : error ? '重试' : children}
    </button>
  </div>
}
