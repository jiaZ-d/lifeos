import { createContext, useContext, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigationType } from 'react-router-dom'

// In-memory view choices scoped to one history entry. Do not put form data,
// search terms, model output or user-entered text in navigation history.
export const PageHistory = createContext(null)

export function useViewChoice(name, initial) {
  const entry = useContext(PageHistory)
  const [value, setValue] = useState(entry?.filters[name] ?? initial)
  useLayoutEffect(() => {
    if (entry) entry.filters[name] = value
  }, [entry, name, value])
  return [value, setValue]
}

function restore(main, { y, focusId, focusTop }) {
  // Data and charts may not be present on the first frame after Back.
  const apply = () => {
    const target = focusId && document.getElementById(focusId)
    // A paged list can now start near the selected row. Its previous
    // absolute scroll distance no longer corresponds to the same content.
    if (focusTop != null) {
      if (!target) return false
      target.focus({ preventScroll: true })
      window.scrollBy(0, target.getBoundingClientRect().top - focusTop)
      return true
    }
    window.scrollTo(0, y)
    if (target) target.focus({ preventScroll: true })
    return (!focusId || target) && document.documentElement.scrollHeight >= y + window.innerHeight - 1
  }
  if (apply()) return
  const controller = new AbortController()
  // On a short page the link can appear without changing the main element's size.
  const Observer = focusId ? MutationObserver : ResizeObserver
  const observer = new Observer(() => {
    if (apply()) stop()
  })
  const timeout = setTimeout(stop, 5000)
  function stop() {
    clearTimeout(timeout)
    controller.abort()
    observer.disconnect()
  }
  for (const event of ['pointerdown', 'wheel', 'keydown', 'touchstart']) {
    window.addEventListener(event, stop, { passive: true, signal: controller.signal })
  }
  observer.observe(main, focusId ? { childList: true, subtree: true } : undefined)
  return stop
}

export function usePagePosition(page, ready) {
  const { key } = useLocation()
  const navigation = useNavigationType()
  const positions = useRef(new Map())
  const lastPage = useRef(null)
  const entry = useMemo(() => positions.current.get(key) || { filters: {} }, [key])

  useLayoutEffect(() => {
    const previous = history.scrollRestoration
    history.scrollRestoration = 'manual'
    return () => { history.scrollRestoration = previous }
  }, [])

  useLayoutEffect(() => {
    if (!ready) return
    const main = document.getElementById('main-content')
    const entries = positions.current
    const changed = lastPage.current !== null && lastPage.current !== page
    lastPage.current = page
    const back = navigation === 'POP' && entries.has(key)
    let stop
    if (changed || back) {
      main.focus({ preventScroll: true })
      if (back) {
        stop = restore(main, entry)
        if (entry.focusTop != null) {
          entry.focusId = null
          entry.focusTop = null
        }
      } else window.scrollTo(0, 0)
    }
    entries.set(key, entry)
    const remember = () => { entry.y = window.scrollY }
    remember()
    if (entries.size > 40) entries.delete(entries.keys().next().value)
    window.addEventListener('scroll', remember, { passive: true })
    return () => {
      window.removeEventListener('scroll', remember)
      stop?.()
    }
  }, [key, page, ready, navigation, entry])
  return entry
}
