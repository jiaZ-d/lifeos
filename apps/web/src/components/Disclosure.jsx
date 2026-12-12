import React from 'react'
import { Icon } from './Icon.jsx'

// 折叠行：全站统一的「可展开」写法——行首箭头，收起时朝右，展开时朝下。
// 目标的计划树、时间轴的分区、知识库的领域都用它。
export function Disclosure({ open, onToggle, icon, className = '', children, ...rest }) {
  return (
    <button type="button" className={`disclosure ${className}`} aria-expanded={open} onClick={onToggle} {...rest}>
      <Icon name="chevronDown" className="chevron" />
      {icon && <Icon name={icon} />}
      {children && <span className="grow">{children}</span>}
    </button>
  )
}
