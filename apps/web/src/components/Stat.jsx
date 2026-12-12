import React from 'react'

// 统计数字：标签 + 数值（+ 单位或「/ 总数」）。汇总面板和统计页共用同一种数字写法。
export function Stat({ label, value, unit, total, className = '', children }) {
  return (
    <div className={`stat ${className}`}>
      <div className="stat-label">{label}</div>
      <div className="stat-value">
        {value}
        {total != null && <small> / {total}</small>}
        {unit && <small> {unit}</small>}
      </div>
      {children}
    </div>
  )
}
