import React, { useEffect, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { api, getToken, setToken } from './api.js'
import { Icon } from './components/Icon.jsx'
import { Loading, Notice } from './components/Feedback.jsx'
import { OfflineCapture } from './components/LocalInbox.jsx'
import { rememberAccount } from './lib/inbox.js'
import { CommandPalette } from './components/CommandPalette.jsx'

const NAV = [
  ['行动', [['/', '今日', 'today'], ['/goals', '目标', 'goal'], ['/board', '看板', 'board']]],
  ['沉淀与回顾', [['/records', '记录', 'records'], ['/knowledge', '知识库', 'knowledge'], ['/timeline', '时间轴', 'timeline'], ['/stats', '统计', 'stats']]],
  ['规划与设置', [['/projections', '未来推演', 'projections'], ['/settings', '设置', 'settings']]],
]

const SPACES = [
  ['今日', 'today', [['/', '今日']]],
  ['计划', 'calendar', [['/agenda', '待办安排'], ['/goals', '目标'], ['/board', '看板'], ['/projections', '未来推演']]],
  ['资料', 'records', [['/records', '记录'], ['/knowledge', '知识库']]],
  ['回顾', 'stats', [['/stats?view=week&current=1', '周回顾'], ['/stats?view=long', '月季回顾'], ['/timeline', '时间轴'], ['/stats', '统计']]],
]

const navKey = account => 'lifeos:spaces:v1:' + account.user_id + ':' + account.created_at

function SpaceNav({ sections, current, close }) {
  return <nav className="spaces" aria-label="工作区">
    {sections.map(([label, icon, items]) => <Link key={label} to={items[0][0]} onClick={close}
      className={current === items ? 'active' : ''} aria-current={current === items ? 'location' : undefined}>
      <Icon name={icon} />{label}
    </Link>)}
  </nav>
}

export default function App() {
  const navigate = useNavigate()
  const [account, setAccount] = useState(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const [spaces, setSpaces] = useState(false)
  const { pathname, search } = useLocation()
  const view = pathname === '/stats' ? new URLSearchParams(search).get('view') : null
  const here = view === 'week' || view === 'long' ? '/stats?view=' + view : pathname
  const activePage = ([to]) => to.split('&')[0] === here
  const currentSpace = spaces && SPACES.find(([, , items]) => items.some(activePage))?.[2]
  const nav = spaces ? [['账户', [['/settings', '设置', 'settings']]]] : NAV
  const toggleSpaces = () => {
    try {
      if (spaces) localStorage.removeItem(navKey(account))
      else localStorage.setItem(navKey(account), '1')
    } catch { /* The navigation choice still applies in this window. */ }
    setSpaces(!spaces)
    setMenuOpen(false)
  }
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
      rememberAccount(profile)
      try { setSpaces(localStorage.getItem(navKey(profile)) === '1') } catch { setSpaces(false) }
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
        if (document.querySelector('[aria-modal="true"]:not(.cmd-panel)')) return
        setMenuOpen(false)
        setPaletteOpen((open) => !open)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  useEffect(() => {
    const switchAccount = event => {
      if ((event.key === 'lifeos_token' || event.key == null) && (localStorage.getItem('lifeos_token') || '') !== getToken()) {
        try { sessionStorage.removeItem('lifeos:verified-tab') } catch { /* optional */ }
        window.location.reload()
      }
    }
    window.addEventListener('storage', switchAccount)
    return () => window.removeEventListener('storage', switchAccount)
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
          {account && <button type="button" className="quick-search" title="全局搜索 (Ctrl+K)" aria-label="全局搜索"
            onClick={() => { setMenuOpen(false); setPaletteOpen(true) }}><Icon name="search" /></button>}
          <button type="button" className="menu-toggle" aria-expanded={menuOpen} aria-controls="main-navigation"
            onClick={() => setMenuOpen(!menuOpen)}>{menuOpen ? '关闭菜单' : '菜单'}</button>
        </div>
        {spaces && <SpaceNav sections={SPACES} current={currentSpace} close={() => setMenuOpen(false)} />}
        <div className={`sidebar-body ${menuOpen ? 'is-open' : ''}`}>
          <nav id="main-navigation" aria-label="主导航">
            {nav.map(([label, items]) => <div className="nav-group" key={label}>
              <div className="nav-label">{label}</div>
              {items.map(([to, name, icon]) => <NavLink key={to} to={to} end={to === '/'}
                onClick={() => setMenuOpen(false)}><Icon name={icon} />{name}</NavLink>)}
              {(spaces || label === '规划与设置') && account?.is_admin && <NavLink to="/users"
                onClick={() => setMenuOpen(false)}><Icon name="users" />用户管理</NavLink>}
            </div>)}
          </nav>
          <div className="sidebar-account">
            {account && <span title={account.username}>{account.username}</span>}
            {account && <button type="button" className="nav-choice" onClick={toggleSpaces}>
              {spaces ? '切回经典导航' : '试用四个工作区'}
            </button>}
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
        {currentSpace?.length > 1 && <nav className="space-pages" aria-label="工作区页面">
          {currentSpace.map(item => <Link key={item[0]} to={item[0]} onClick={() => setMenuOpen(false)}
            aria-current={activePage(item) ? 'page' : undefined}>{item[1]}</Link>)}
        </nav>}
        {checkFailed ? (
          <><Notice notice={{ error: true, text: '无法加载账户信息，请检查服务连接。' }}>
            <button type="button" className="text-button" onClick={() => setRetry((n) => n + 1)}>重试</button>
          </Notice>
          <OfflineCapture /></>
        ) : account ? <Outlet context={account} /> : <Loading />}
      </main>
      {paletteOpen && account && <CommandPalette onClose={() => setPaletteOpen(false)} />}
    </div>
  )
}
