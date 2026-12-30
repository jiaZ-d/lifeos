import React, { useLayoutEffect, useRef, useState } from 'react'
import Vditor from 'vditor'
import 'vditor/dist/index.css'
import { api } from '../api.js'
import { editorRuntime } from '../lib/editorRuntime.js'

function initializeUndo(editor) {
  // Vditor defers even the initial snapshot. A quick edit would replace it.
  editor.clearStack()
  const { vditor } = editor
  const view = vditor[vditor.currentMode]
  const undo = vditor.toolbar.elements.undo.firstElementChild
  const disabled = 'vditor-menu--disabled'
  let pendingUntil = 0
  function edited() {
    if (view.composingLock) return
    pendingUntil = performance.now() + vditor.options.undoDelay
    if (undo.classList.contains(disabled)) undo.classList.remove(disabled)
  }
  // Ctrl+Z also goes through the toolbar. Flush only on an explicit undo,
  // keeping Vditor's normal grouping and avoiding a snapshot per keystroke.
  function flush() {
    if (view.composingLock || performance.now() >= pendingUntil) return
    pendingUntil = 0
    vditor.undo.addToUndoStack(vditor)
  }
  // Bind to this editor's nodes only. Vditor replaces them on destroy.
  view.element.addEventListener('input', edited)
  view.element.addEventListener('compositionend', edited)
  undo.addEventListener('click', flush, true)
  undo.addEventListener('touchstart', flush, true)
}

export default function KnowledgeEditor({ fallback: Fallback, content, mode, readValue, onReady, onChange, onUpload, onError }) {
  const host = useRef(null)
  const current = useRef({ content, onChange, onUpload, onError, onReady })
  current.current = { content, onChange, onUpload, onError, onReady }

  const [status, setStatus] = useState('loading')
  useLayoutEffect(() => {
    let active = true
    let ready = false
    let editor
    const getValue = () => ready ? editor.getValue() : current.current.content

    // Reading the latest props here preserves changes while scripts load.
    const create = () => new Vditor(host.current, {
      cdn: '/vditor',
      lang: 'zh_CN',
      // The local sprite is already loaded. Don't synchronously fetch it
      // or insert another set of SVG symbols on every mode change.
      icon: undefined,
      mode: mode === 'split' ? 'sv' : 'ir',
      height: 480,
      cache: { enable: false },
      value: current.current.content,
      preview: { mode: 'both', delay: 300, markdown: { sanitize: true } },
      toolbar: ['headings', 'bold', 'italic', 'strike', '|', 'list', 'ordered-list', 'check', '|',
        'quote', 'link', 'code', 'inline-code', 'table', 'upload', 'undo', 'redo'],
      input: (value) => { if (active) current.current.onChange(value) },
      after: () => {
        if (!active) {
          editor.destroy()
          return
        }
        initializeUndo(editor)
        ready = true
        setStatus('ready')
        current.current.onReady?.(editor.getValue())
      },
      upload: {
        handler: async (files) => {
          const images = Array.from(files || []).filter((file) => file.type.startsWith('image/'))
          if (!images.length) return '请选择图片文件'
          current.current.onUpload(true)
          try {
            for (const image of images) {
              const extension = (image.type.split('/')[1] || 'png').replace('jpeg', 'jpg').replace('svg+xml', 'svg')
              const form = new FormData()
              form.append('file', image, `note-image.${extension}`)
              const { url } = await api.postForm('/api/knowledge/upload-image', form)
              if (!active) break
              editor.insertValue(`![图片](${url})\n`)
              current.current.onChange(editor.getValue())
            }
          } catch (error) {
            if (active) current.current.onError(error.message)
          } finally {
            if (active) current.current.onUpload(false)
          }
          return null
        },
      },
    })

    editorRuntime().then(ok => {
      if (!active) return
      if (!ok) {
        setStatus('fallback')
        return
      }
      editor = create()
      readValue.current = getValue
    })
    return () => {
      active = false
      if (readValue.current === getValue) readValue.current = null
      if (ready) editor.destroy()
    }
  }, [mode, readValue])

  if (status === 'fallback') return <Fallback content={content} onChange={onChange} />
  return <>
    {status === 'loading' && <p role="status">正在打开编辑器…</p>}
    <div className="kb-editor-shell" ref={host} />
  </>
}
