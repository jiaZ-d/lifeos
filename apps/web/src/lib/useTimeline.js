import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api } from '../api.js'

export function rowId(entry) {
  return 'tl-entry-' + entry.id + '@' + entry.created_at
}

function cursorParams(kind, cursor) {
  return '&' + new URLSearchParams({ [kind + '_at']: cursor.at, [kind + '_id']: cursor.id })
}

// A position consists of a timestamp and a tie-breaking id. App history keeps
// only these two values and a screen offset, never the list or decrypted text.
export function useTimeline(view, anchor, position) {
  const url = `/api/timeline?view=${view}&date=${anchor}&limit=50`
  const [data, setData] = useState(null)
  const [failure, setFailure] = useState(null)
  const [revision, setRevision] = useState(0)
  const [pending, setPending] = useState(null)
  const [error, setError] = useState(null)
  const pageRequest = useRef(null)
  const move = useRef(null)

  const cancelPage = () => {
    pageRequest.current?.abort()
    pageRequest.current = null
    move.current = null
    setPending(null)
  }

  useEffect(() => {
    const request = new AbortController()
    const { signal } = request
    setFailure(null)
    setError(null)
    setPending(null)
    setData(null)
    api.get(url + (position ? cursorParams('around', position) : ''), { signal }).then(next => {
      if (signal.aborted) return
      if (position && !next.entries.some(e => e.id === position.id && e.created_at === position.at)) {
        next.missing = { id: position.id, created_at: position.at }
      }
      setData(next)
    }).catch(e => {
      if (!signal.aborted) setFailure(e.message)
    })
    return () => {
      request.abort()
      pageRequest.current?.abort()
      pageRequest.current = null
      move.current = null
    }
  }, [url, position, revision])

  // Keep a period report mounted when hopping between either end of the
  // list. Only rows and cursors change. A late response cannot change views.
  const read = async kind => {
    if (!data || pageRequest.current) return
    const before = kind === 'before'
    const extend = before || kind === 'after'
    const cursor = before ? data.previous_cursor : data.next_cursor
    if (extend && !cursor) return
    const request = new AbortController()
    pageRequest.current = request
    setPending(kind)
    setError(null)
    try {
      const query = extend ? cursorParams(kind, cursor) : '&edge=' + kind
      const next = await api.get(url + query, { signal: request.signal })
      if (request.signal.aborted) return
      let entries = next.entries
      if (extend) {
        entries = before ? [...entries, ...data.entries] : [...data.entries, ...entries]
      }
      if (kind !== 'after' && next.entries.length) {
        move.current = rowId(next.entries.at(kind === 'first' ? 0 : -1))
      }
      setData({
        ...data, entries, missing: null,
        previous_cursor: kind === 'after' ? data.previous_cursor : next.previous_cursor,
        next_cursor: before ? data.next_cursor : next.next_cursor,
      })
    } catch (e) {
      if (!request.signal.aborted) setError({ kind, message: e.message })
    } finally {
      if (!request.signal.aborted) {
        pageRequest.current = null
        setPending(null)
      }
    }
  }

  useLayoutEffect(() => {
    if (!move.current) return
    const target = document.getElementById(move.current)
    move.current = null
    target?.focus({ preventScroll: true })
    target?.scrollIntoView({ block: 'center' })
  }, [data])

  return {
    data: data?.view === view && data.anchor === anchor ? data : null,
    failure, retry: () => setRevision(n => n + 1),
    pending, error, read, cancelPage,
  }
}
