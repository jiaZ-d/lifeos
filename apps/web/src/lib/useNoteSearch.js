import { useEffect, useRef, useState } from 'react'
import { api } from '../api.js'

// Retain the active result list while its note is open. A changed library
// invalidates that list, including after a save, move or deletion.
export function useNoteSearch(term, library, keepForReturn) {
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(false)
  const request = useRef(null)
  const current = result?.source === library && result?.term === term ? result : null

  const fetchPage = async previous => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    const { signal } = controller
    const query = new URLSearchParams({ q: term, limit: 40, ...previous?.next })
    setLoading(true)
    try {
      const found = await api.get('/api/knowledge/search?' + query, { signal })
      if (!signal.aborted) setResult({
        term, source: library, notes: previous ? [...previous.notes, ...found.notes] : found.notes,
        next: found.next_cursor,
      })
    } catch (error) {
      if (!signal.aborted) setResult({ term, source: library, notes: [], ...previous, error: error.message })
    } finally {
      if (!signal.aborted) setLoading(false)
    }
  }

  useEffect(() => {
    setLoading(false)
    if (result?.source !== library || (!term && !keepForReturn)) setResult(null)
    const timer = term && library && !current ? setTimeout(() => fetchPage(null), 100) : null
    return () => {
      request.current?.abort()
      clearTimeout(timer)
    }
  }, [term, library])

  return {
    notes: current?.notes || [], next: current?.next, error: current?.error,
    pending: !current || loading, more: () => fetchPage(current),
  }
}
