// LifeOS frontend entry
import React from 'react'
import ReactDOM from 'react-dom/client'
import { createBrowserRouter, defer, RouterProvider } from 'react-router-dom'
import { api, getToken } from './api.js'
import App from './App.jsx'
import Login from './pages/Login.jsx'
import Today from './pages/Today.jsx'
import './styles.css'

const page = (load) => async () => ({ Component: (await load()).default })

const router = createBrowserRouter([
  { path: '/login', element: <Login /> },
  {
    path: '/',
    element: <App />,
    children: [
      { index: true, element: <Today /> },
      { path: 'agenda', lazy: page(() => import('./pages/Agenda.jsx')) },
      { path: 'records', lazy: page(() => import('./pages/Records.jsx')) },
      { path: 'timeline', lazy: page(() => import('./pages/Timeline.jsx')) },
      {
        path: 'knowledge', lazy: page(() => import('./pages/Knowledge.jsx')),
        // Start the directory in parallel with this route's assets. Never hold
        // navigation or local draft recovery on the network response.
        loader: ({ request }) => getToken()
          ? defer({ library: api.get('/api/knowledge/library', { signal: request.signal }) }) : null,
        shouldRevalidate: () => false,
      },
      { path: 'goals', lazy: page(() => import('./pages/Goals.jsx')) },
      { path: 'board', lazy: page(() => import('./pages/Board.jsx')) },
      { path: 'projections', lazy: page(() => import('./pages/Projections.jsx')) },
      { path: 'stats', lazy: page(() => import('./pages/Stats.jsx')) },
      { path: 'settings', lazy: page(() => import('./pages/Settings.jsx')) },
      { path: 'users', lazy: page(() => import('./pages/Users.jsx')) },
    ],
  },
])

ReactDOM.createRoot(document.getElementById('root')).render(<RouterProvider router={router} />)

// PWA：仅生产构建注册 Service Worker（开发环境不缓存，避免 HMR 混乱）
if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  // 已有旧版 Service Worker 在接管时，新版本上线后自动刷新一次，
  // 页面不会继续停留在旧缓存给出的数据上
  let hadController = Boolean(navigator.serviceWorker.controller)
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    if (!hadController) {
      hadController = true
      return
    }
    window.location.reload()
  })
  // updateViaCache: 'none'：检查 sw.js 更新时不经过浏览器缓存
  window.addEventListener('load', () =>
    navigator.serviceWorker.register('/sw.js', { updateViaCache: 'none' }).catch(() => {}))
}
