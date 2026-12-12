import React, { useEffect, useRef } from 'react'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import Vditor from 'vditor'
import 'vditor/dist/index.css'
import { api } from '../api.js'

export function KnowledgeArticle({ content }) {
  return content.trim()
    ? <div className="kb-article md" dangerouslySetInnerHTML={{
      __html: DOMPurify.sanitize(marked.parse(content, { breaks: true }), { USE_PROFILES: { html: true } }),
    }} />
    : <p className="kb-article muted">这篇笔记还没有正文。</p>
}

export default function KnowledgeEditor({ content, mode, readValue, onReady, onChange, onUpload, onError }) {
  const host = useRef(null)
  const current = useRef({ content, onChange, onUpload, onError, onReady })
  current.current = { content, onChange, onUpload, onError, onReady }

  useEffect(() => {
    let active = true
    let ready = false
    const editor = new Vditor(host.current, {
      cdn: '/vditor',
      lang: 'zh_CN',
      mode: mode === 'split' ? 'sv' : 'ir',
      height: 480,
      cache: { enable: false },
      value: current.current.content,
      preview: { mode: 'both', delay: 300, markdown: { sanitize: true } },
      toolbar: ['headings', 'bold', 'italic', 'strike', '|', 'list', 'ordered-list', 'check', '|',
        'quote', 'link', 'code', 'inline-code', 'table', 'upload', 'undo', 'redo'],
      input: (value) => { if (active) current.current.onChange(value) },
      after: () => {
        ready = true
        if (active) {
          current.current.onReady?.(editor.getValue())
          if (!active) editor.destroy()
        }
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
    const getValue = () => ready ? editor.getValue() : current.current.content
    readValue.current = getValue
    return () => {
      active = false
      if (readValue.current === getValue) readValue.current = null
      if (ready) editor.destroy()
    }
  }, [mode, readValue])

  return <div className="kb-editor-shell" ref={host} />
}
