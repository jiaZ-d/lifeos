import { useEffect, useRef, useState } from 'react'
import { api } from '../api.js'

const SIZE = 50

// The server orders by time and id. Keep the cursor separate from the rows
// so that deleting the last visible item doesn't move the next page.
export function useEntryPages(category, linkedId, linkedAt) {
  const url = linkedId ? '/api/entries?entry_id=' + linkedId + (linkedAt ? '&entry_at=' + encodeURIComponent(linkedAt) : '')
    : `/api/entries?category=${category}&limit=${SIZE}`
  const [page, setPage] = useState(null)
  const request = useRef(null)
  const current = page?.url === url ? page : { url, items: [], pending: true }

  const fetchRows = async (cursor = null) => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    const after = cursor ? '&' + new URLSearchParams(cursor) : ''
    setPage({ ...current, pending: true, error: null })
    try {
      const rows = await api.get(url + after, { signal: controller.signal })
      if (controller.signal.aborted) return
      const last = rows.at(-1)
      const next = !linkedId && rows.length === SIZE ? { before: last.created_at, before_id: last.id } : null
      setPage(previous => ({
        url, items: cursor ? [...previous.items, ...rows] : rows, next,
      }))
    } catch (error) {
      if (controller.signal.aborted) return
      setPage(previous => ({ ...previous, pending: false, error: error.message }))
    }
  }

  useEffect(() => {
    fetchRows()
    return () => request.current?.abort()
  }, [url])

  return {
    ...current,
    load: () => fetchRows(),
    more: () => fetchRows(current.next),
    remove: id => setPage(previous => previous && ({
      ...previous, items: previous.items.filter(entry => entry.id !== id),
    })),
  }
}
