import React, { lazy, Suspense } from 'react'

// An unavailable local asset should still leave safe, readable text.
function PlainText({ content, className }) {
  return <div className={`md ${className}`} style={{ whiteSpace: 'pre-wrap' }}>{content}</div>
}
export const prepareMarkdown = () => import('./RenderedMarkdown.jsx').catch(() => ({ default: PlainText }))
const Rendered = lazy(prepareMarkdown)

// 通用的 Markdown 渲染（小结、周报等）。知识库的阅读视图复用同一套样式。
export function Markdown({ content, className = '' }) {
  if (!content?.trim()) return null
  return <Suspense fallback={<p className="muted" role="status">正在加载正文…</p>}>
    <Rendered content={content} className={className} />
  </Suspense>
}
