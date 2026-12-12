import React from 'react'
import { Icon } from './Icon.jsx'

// 分段选择：一组互斥的小选项（视图、层级、编辑模式、记录分类）。
// 每项可以是 { value, label, icon }，也可以是简写的 [value, label, icon?]。
export function Segmented({ label, options, value, onChange, disabled = false, className = '' }) {
  return (
    <div className={`segmented ${className}`} role="group" aria-label={label}>
      {options.map((option) => {
        const item = Array.isArray(option) ? { value: option[0], label: option[1], icon: option[2] } : option
        return (
          <button key={item.value} type="button" aria-pressed={value === item.value}
            className={value === item.value ? 'active' : ''} disabled={disabled}
            onClick={() => onChange?.(item.value)}>
            {item.icon && <Icon name={item.icon} />}{item.label}
          </button>
        )
      })}
    </div>
  )
}
