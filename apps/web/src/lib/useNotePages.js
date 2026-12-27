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
    return notes.length === folder.count
      ? { notes, has_more: false }
      : { notes: [], has_more: true, pending: true }
  }, [library, folder])
  const current = page?.source === source ? page : source

  const fetchPage = async previous => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    const query = new URLSearchParams()
    if (folder) query.set('folder_id', folder.id)
    const last = previous.notes.at(-1)
    if (last) {
      query.set('before', last.updated_at)
      query.set('before_id', last.id)
    }
    setPage({ ...previous, source, pending: true, error: null })
    try {
      const data = await api.get('/api/knowledge/notes?' + query, { signal: controller.signal })
      if (!controller.signal.aborted) {
        setPage({ source, notes: [...previous.notes, ...data.notes], has_more: data.has_more })
      }
    } catch (error) {
      if (!controller.signal.aborted) setPage({ ...previous, source, pending: false, error: error.message })
    }
  }

  useEffect(() => {
    if (source.pending) fetchPage(source)
    else setPage(null)
    return () => request.current?.abort()
  }, [source])

  return { ...current, more: () => fetchPage(current) }
}
