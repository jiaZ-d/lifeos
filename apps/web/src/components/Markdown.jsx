import React from 'react'
import { marked } from 'marked'
import DOMPurify from 'dompurify'

// 通用的 Markdown 渲染（小结、周报等）。知识库的阅读视图复用同一套样式。
export function Markdown({ content, className = '' }) {
  if (!content?.trim()) return null
  return <div className={`md ${className}`} dangerouslySetInnerHTML={{
    __html: DOMPurify.sanitize(marked.parse(content, { breaks: true }), { USE_PROFILES: { html: true } }),
  }} />
}
