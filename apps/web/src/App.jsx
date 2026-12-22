import React, { useEffect, useState } from 'react'
import { Link, NavLink, Outlet, useNavigate } from 'react-router-dom'
import { api, getToken, setToken } from './api.js'
import { Icon } from './components/Icon.jsx'
import { Loading, Notice } from './components/Feedback.jsx'
import { CommandPalette } from './components/CommandPalette.jsx'

const NAV = [
  ['行动', [['/', '今日', 'today'], ['/goals', '目标', 'goal'], ['/board', '看板', 'board']]],
  ['沉淀与回顾', [['/records', '记录', 'records'], ['/knowledge', '知识库', 'knowledge'], ['/timeline', '时间轴', 'timeline'], ['/stats', '统计', 'stats']]],
  ['规划与设置', [['/projections', '未来推演', 'projections'], ['/settings', '设置', 'settings']]],
]

export default function App() {
  const navigate = useNavigate()
  const [account, setAccount] = useState(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const [checkFailed, setCheckFailed] = useState(false)
  const [retry, setRetry] = useState(0)
  const [paletteOpen, setPaletteOpen] = useState(false)
  // 主题：默认跟随系统，切换后记住选择并通知图表重绘
  const [theme, setTheme] = useState(() => {
    const saved = localStorage.getItem('lifeos_theme')
    if (saved) return saved
    return window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
  })

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    localStorage.setItem('lifeos_theme', theme)
    window.dispatchEvent(new Event('lifeos-theme'))
  }, [theme])

  useEffect(() => {
    if (!getToken()) {
      navigate('/login', { replace: true })
      return undefined
    }
    let active = true
    setCheckFailed(false)
    api.get('/api/auth/me').then((profile) => {
      if (!active) return
      setAccount(profile)
    }).catch(() => {
      if (active) setCheckFailed(true)
    })
    return () => { active = false }
  }, [navigate, retry])

  useEffect(() => {
    const onKey = (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setPaletteOpen((open) => !open)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const logout = () => {
    setToken('')
    navigate('/login', { replace: true })
  }

  return (
    <div className="layout">
      <a href="#main-content" className="skip-link">跳到正文</a>
      <aside className="sidebar">
        <div className="sidebar-top">
          <Link className="logo" to="/" onClick={() => setMenuOpen(false)}>
            <span className="logo-tile" aria-hidden="true">L</span>LifeOS
          </Link>
          <button type="button" className="menu-toggle" aria-expanded={menuOpen} aria-controls="main-navigation"
            onClick={() => setMenuOpen(!menuOpen)}>{menuOpen ? '关闭菜单' : '菜单'}</button>
        </div>
        {/* 窄屏下导航和账号栏一起收进「菜单」，顶栏只留标识和开关 */}
        <div className={`sidebar-body ${menuOpen ? 'is-open' : ''}`}>
          <nav id="main-navigation" aria-label="主导航">
            {NAV.map(([label, items]) => <div className="nav-group" key={label}>
              <div className="nav-label">{label}</div>
              {items.map(([to, name, icon]) => <NavLink key={to} to={to} end={to === '/'}
                onClick={() => setMenuOpen(false)}><Icon name={icon} />{name}</NavLink>)}
              {label === '规划与设置' && account?.is_admin && <NavLink to="/users"
                onClick={() => setMenuOpen(false)}><Icon name="users" />用户管理</NavLink>}
            </div>)}
          </nav>
          <div className="sidebar-account">
            {account && <span title={account.username}>{account.username}</span>}
            <div className="account-actions">
              <button type="button" className="icon-button theme-toggle"
                aria-label={theme === 'dark' ? '切换到浅色模式' : '切换到深色模式'}
                title={theme === 'dark' ? '浅色模式' : '深色模式'}
                onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>
                <Icon name={theme === 'dark' ? 'sun' : 'moon'} />
              </button>
              <button type="button" onClick={logout}>退出登录</button>
            </div>
          </div>
        </div>
      </aside>
      <main className="main" id="main-content" tabIndex={-1}>
        {checkFailed ? (
          <Notice notice={{ error: true, text: '无法加载账户信息，请检查服务连接。' }}>
            <button type="button" className="text-button" onClick={() => setRetry((n) => n + 1)}>重试</button>
          </Notice>
        ) : account ? <Outlet context={account} /> : <Loading />}
      </main>
      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} />
    </div>
  )
}
