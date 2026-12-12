import React from 'react'
import { Icon } from './Icon.jsx'

// 统一的就地反馈：提示条、加载、空状态、横幅。各页面不再各写一套。

// notice 形如 { text, error? }；error 为真时是红色提示条。
export function Notice({ notice, children }) {
  if (!notice && !children) return null
  return (
    <div className={notice?.error ? 'notice error' : 'notice'} role={notice?.error ? 'alert' : 'status'}>
      {notice?.text}
      {children}
    </div>
  )
}

export function Loading({ label = '正在加载…' }) {
  return <div className="card loading" role="status">{label}</div>
}

// title 是一句结论；children 是补充说明或下一步；action 是唯一的主操作。
export function EmptyState({ title, children, action }) {
  return (
    <div className="empty-state">
      {title && <p className="empty-title">{title}</p>}
      {children}
      {action && <div className="row">{action}</div>}
    </div>
  )
}

// 横幅：一句话说明 + 可选操作（撤销、关闭）。tone: warn 用于需要留意的系统行为。
export function Callout({ tone = 'info', icon, actions, children }) {
  return (
    <div className={`callout ${tone}`} role="status">
      {icon && <Icon name={icon} size={16} />}
      <div className="grow">{children}</div>
      {actions && <div className="callout-actions">{actions}</div>}
    </div>
  )
}
