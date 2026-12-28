import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api.js'

// Keep only the open list and the library's first page. A notebook whose
// titles all fit on that first page needs no separate request.
export function useNotePages(library, folder) {
  const [page, setPage] = useState(null)
  const request = useRef(null)
  const source = useMemo(() => {
    if (!library) return { notes: [], has_more: false }
    if (!folder) return { notes: library.notes, has_more: library.has_more }
    const notes = library.notes.filter(note => note.folder_id === folder.id)
    // These titles are already available and in the correct order. Keep them
    // readable while checking the current first page, including any new arrivals.
    if (notes.length === folder.count) return { notes, has_more: false }
    // If every slot in the library page belongs to this book, that page
    // already is the book's complete first page, including the last cursor.
    if (library.has_more && notes.length && notes.length === library.notes.length) {
      return { notes, has_more: true }
    }
    return { notes, has_more: true, pending: true, refreshing: true }
  }, [library, folder])
  const current = page?.source === source ? page : source

  const fetchPage = async previous => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    const query = new URLSearchParams()
    if (folder) {
      query.set('folder_id', folder.id)
      query.set('folder_created_at', folder.created_at)
    }
    // A partial list from /library is not a cursor. Even a retry must replace
    // that list from the top, since notes may have moved in or out since then.
    const retained = previous.refreshing ? [] : previous.notes
    const last = retained.at(-1)
    if (last) {
      query.set('before', last.updated_at)
      query.set('before_id', last.id)
    }
    if (!previous.pending) setPage({ ...previous, source, pending: true, error: null })
    try {
      const data = await api.get('/api/knowledge/notes?' + query, { signal: controller.signal })
      if (!controller.signal.aborted) {
        setPage({ source, notes: retained.length ? [...retained, ...data.notes] : data.notes, has_more: data.has_more })
      }
    } catch (error) {
      if (controller.signal.aborted) return
      if (error.status === 412) setPage({ source, stale: true, notes: [], has_more: false })
      else setPage({ ...previous, source, pending: false, error: error.message })
    }
  }

  useEffect(() => {
    if (source.pending) fetchPage(source)
    else setPage(null)
    return () => request.current?.abort()
  }, [source])

  return { ...current, more: () => fetchPage(current) }
}
