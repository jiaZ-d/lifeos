import test from 'node:test'
import assert from 'node:assert/strict'
import { webcrypto } from 'node:crypto'
import { isRecordDraft, recordPreview } from '../src/lib/recordDraft.js'

globalThis.crypto ??= webcrypto
const { draftKey, isOtherDraft, newId, otherDrafts, readDraft, writeDraft } = await import('../src/lib/drafts.js')

const account = { user_id: 1, created_at: '2025-01-01T08:00:00' }
const key = draftKey(account, 'records')
const other = k => k.replace(/:[a-f0-9]{32}:records$/, ':' + newId() + ':records')
const entry = { cat: 'work', form: { title: '', content: '写作摘要', tags: '' }, requestId: newId() }

function storage(t) {
  // This file runs in its own node:test process. Never read the real store.
  const data = Object.create(null)
  Object.defineProperties(data, {
    getItem: { value: key => data[key] ?? null },
    setItem: { value: (k, v) => { data[k] = v }, configurable: true },
    removeItem: { value: key => { delete data[key] } },
  })
  Object.defineProperty(globalThis, 'localStorage', { value: data, configurable: true })
  t.after(() => { delete globalThis.localStorage })
  return data
}

test('recovery is limited to another window of this account, creation time and area', t => {
  storage(t)
  const source = other(key)
  assert.ok(isOtherDraft(key, source))
  for (const candidate of [key, key + 'x', null, other(draftKey({ ...account, user_id: 2 }, 'records')),
    other(draftKey({ ...account, created_at: '2025-01-01T08:00:01' }, 'records')), draftKey(account, 'knowledge')]) {
    assert.equal(isOtherDraft(key, candidate), false)
    if (candidate) writeDraft(candidate, entry)
  }
  assert.ok(writeDraft(source, entry))
  const [item] = otherDrafts(key, recordPreview)
  assert.deepEqual(otherDrafts(key, recordPreview).map(x => x.key), [source])
  assert.equal(item.label, entry.form.content)
  assert.equal(item.data.requestId, entry.requestId)
})

test('record recovery skips private and malformed neighbors while keeping old and new shapes', t => {
  const store = storage(t)
  store[other(key)] = '{'
  for (const change of [{ is_private: true }, { pin: 'never' }, { file: {} }, { cat: 'toString' },
    { form: { title: {} } }, { editing: { is_private: true } }, { extras: { work: null } },
    { editing: { id: 3 } }, { copyCategories: ['unknown'] }]) {
    assert.equal(isRecordDraft({ ...entry, ...change }), false)
    writeDraft(other(key), { ...entry, ...change })
  }
  const legacy = { ...entry, extra: { minutes: '50' } }
  const pending = { ...entry, pendingId: 7, pendingVersion: '2026-01-01T00:00:00', extras: { study: { minutes: '10' } } }
  const a = other(key), b = other(key)
  store[a] = JSON.stringify({ ...legacy, savedAt: 10 })
  store[b] = JSON.stringify({ ...pending, savedAt: 20 })
  const items = otherDrafts(key, recordPreview)
  assert.deepEqual(items.map(item => item.key), [b, a])
  assert.equal(items[0].data.pendingVersion, pending.pendingVersion)
  assert.equal(items[1].data.extra.minutes, '50')
})

test('a failed storage write preserves the existing copy and reports failure', t => {
  const store = storage(t)
  assert.ok(writeDraft(key, entry))
  Object.defineProperty(store, 'setItem', { value: () => { throw new Error('quota') } })
  assert.equal(writeDraft(key, { ...entry, form: { title: 'new' } }), false)
  assert.equal(readDraft(key, null).form.content, entry.form.content)
  assert.equal(writeDraft(key, null), true)
  assert.equal(readDraft(key, null), null)
})

test('notebook deletion compares links only, ignoring text changes, foreign accounts and broken tabs', async t => {
  storage(t)
  const { otherNoteRefs } = await import('../src/lib/noteDraft.js')
  const local = draftKey(account, 'knowledge')
  const source = local.replace(/:[a-f0-9]{32}:knowledge$/, ':' + newId() + ':knowledge')
  const tab = { key: 'note-1', note: { id: 3, content_md: '原文' },
    draft: { folder_id: 7, title: '未提交的标题', content_md: '不可上传的正文' } }
  for (const k of [local, source, source.replace(':1:', ':2:'), source.replace('T08:', 'T09:')]) {
    writeDraft(k, { tabs: [tab] })
  }
  writeDraft(source.replace(/:[a-f0-9]{32}:knowledge$/, ':' + newId() + ':knowledge'), { tabs: [{}] })
  const known = otherNoteRefs(local)
  assert.deepEqual(known, [{ key: source + ':note-1', noteId: 3, draft: { folder_id: 7 } }])
  tab.draft.content_md = '刚刚的输入'
  writeDraft(source, { tabs: [tab] })
  assert.deepEqual(otherNoteRefs(local), known)
  tab.draft.folder_id = 9
  writeDraft(source, { tabs: [tab] })
  assert.notDeepEqual(otherNoteRefs(local), known)
  writeDraft(source, null)
  assert.deepEqual(otherNoteRefs(local), [])
})
