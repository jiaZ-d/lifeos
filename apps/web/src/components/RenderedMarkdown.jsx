import React from 'react'
import { marked } from 'marked'
import DOMPurify from 'dompurify'

export default function RenderedMarkdown({ content, className }) {
  return <div className={`md ${className}`} dangerouslySetInnerHTML={{
    __html: DOMPurify.sanitize(marked.parse(content, { breaks: true }), { USE_PROFILES: { html: true } }),
  }} />
}
