import React from 'react'

export default function VersionDiff({ changes }) {
  if (!changes.length) return null
  return <div className="record-diff stack" tabIndex={0} role="region" aria-label="版本差异">
    {changes.map(([field, savedText, draftText], i) => <section key={i}>
      <h3 className="sub-heading">{field}</h3>
      <div><span>已保存</span><p>{savedText}</p></div>
      <div><span>当前输入</span><p>{draftText}</p></div>
    </section>)}
  </div>
}
