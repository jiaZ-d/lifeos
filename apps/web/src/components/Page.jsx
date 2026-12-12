import React from 'react'

// 统一的页头 + 内容容器。容器随可用宽度铺满（自适应），由样式表控制超宽兜底。
export function Page({ title, desc, actions, children }) {
  return (
    <div className="page-content">
      <header className="page-heading">
        <div>
          <h1 className="page-title">{title}</h1>
          {desc && <p>{desc}</p>}
        </div>
        {actions && <div className="row">{actions}</div>}
      </header>
      {children}
    </div>
  )
}
