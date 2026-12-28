import { otherDrafts } from './drafts.js'

export const isNoteDraft = tab => typeof tab?.draft?.title === 'string' &&
  typeof tab.draft.content_md === 'string' && Number.isInteger(tab.draft.folder_id) &&
  (tab.note?.content_md == null || typeof tab.note.content_md === 'string') &&
  /^(draft|note)-\d+$/.test(tab.key)

export const notePreview = data => Array.isArray(data?.tabs) && data.tabs.every(isNoteDraft) &&
  data.tabs.map(tab => tab.draft.title || '无标题笔记').join('、')

// Keep only the local tab identity and its references during a confirmation.
// An edit to the text alone does not change the set being checked.
export function otherNoteRefs(storageKey) {
  const refs = []
  for (const { key, data } of otherDrafts(storageKey, notePreview)) {
    for (const tab of data.tabs) {
      const noteId = tab.note?.id ?? tab.noteId
      const folderId = tab.draft.folder_id
      refs.push({
        key: key + ':' + tab.key,
        noteId: Number.isSafeInteger(noteId) && noteId > 0 ? noteId : null,
        draft: { folder_id: Number.isSafeInteger(folderId) && folderId > 0 ? folderId : null },
      })
    }
  }
  return refs.sort((a, b) => a.key.localeCompare(b.key))
}
