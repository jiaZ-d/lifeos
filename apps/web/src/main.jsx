// LifeOS frontend entry
import React from 'react'
import ReactDOM from 'react-dom/client'
import { createBrowserRouter, RouterProvider } from 'react-router-dom'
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
      { path: 'records', lazy: page(() => import('./pages/Records.jsx')) },
      { path: 'timeline', lazy: page(() => import('./pages/Timeline.jsx')) },
      { path: 'knowledge', lazy: page(() => import('./pages/Knowledge.jsx')) },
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
  window.addEventListener('load', () => navigator.serviceWorker.register('/sw.js').catch(() => {}))
}
