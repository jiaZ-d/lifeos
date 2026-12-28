import { useEffect, useRef, useState } from 'react'
import { api } from '../api.js'

// Retain the active result list while its note is open. A changed library
// invalidates that list, including after a save, move or deletion.
export function useNoteSearch({ term, library, keepForReturn, folder, titleOnly, composing }) {
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)
  const request = useRef(null)
  const timer = useRef(null)
  const wasEmpty = useRef(true)
  const current = result?.source === library && result?.term === term && result?.folder === folder &&
    result?.titleOnly === titleOnly ? result : null

  const fetchPage = async previous => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    const { signal } = controller
    const context = { term, source: library, folder, titleOnly }
    const query = {
      q: term, limit: 40, title_only: titleOnly, ...previous?.next,
      ...(folder && { folder_id: folder.id, folder_created_at: folder.created_at }),
    }
    setLoading(true)
    try {
      const found = await api.post('/api/knowledge/search', query, { signal })
      if (!signal.aborted) setResult({
        ...context, notes: previous ? [...previous.notes, ...found.notes] : found.notes,
        next: found.next_cursor,
      })
    } catch (error) {
      if (!signal.aborted) setResult({ ...context, notes: [], ...previous, error: error.message })
    } finally {
      if (!signal.aborted) setLoading(false)
    }
  }

  // Enter can consume the pending timer once. It must never replay an active
  // search, request the next page or submit an unfinished IME composition.
  const submit = () => {
    if (composing || timer.current === null) return
    clearTimeout(timer.current)
    timer.current = null
    fetchPage(null)
  }

  useEffect(() => {
    setLoading(false)
    if (result?.source !== library || (!term && !keepForReturn)) setResult(null)
    // Uncommitted IME candidates must neither search nor consume the blank
    // field. A whole committed phrase can then follow the same fast path as
    // a paste. Ordinary typing and single characters still share one timer.
    if (composing) return
    const phrase = wasEmpty.current && /^../u.test(term)
    wasEmpty.current = !term
    if (term && library && !current) {
      const filtering = result?.source === library && result.term === term
      if (!loading && (phrase || filtering)) fetchPage(null)
      else timer.current = setTimeout(submit, 100)
    }
    return () => {
      request.current?.abort()
      clearTimeout(timer.current)
      timer.current = null
    }
  }, [term, library, folder, titleOnly, composing])

  return {
    notes: current?.notes || [], next: current?.next, error: current?.error,
    pending: !current || loading || composing, submit, more: () => !composing && fetchPage(current),
  }
}
