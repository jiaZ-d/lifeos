import React from 'react'

// 表单字段：标签在上、控件在下。设置页、记录页、推演页的具名字段统一用它，
// 不再用占位文字充当标签（填入内容后就看不出字段含义）。
export function Field({ label, hint, className = '', children, ...rest }) {
  return (
    <label className={`field ${className}`} {...rest}>
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  )
}

// 复选框行：点击文字即可勾选。
export function Check({ label, className = '', ...rest }) {
  return (
    <label className={`check ${className}`}>
      <input type="checkbox" {...rest} />
      <span>{label}</span>
    </label>
  )
}
