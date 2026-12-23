import React from 'react'

export default function EstimateErrors({ mae }) {
  return <div className="week-errors">
    {Object.entries({ base: '基础估时', suggested: '系统建议', confirmed: '确认计划' }).map(([key, name]) =>
      <div key={key}><span className="muted">{name}</span><strong>{mae[key]} 分钟</strong></div>)}
  </div>
}
