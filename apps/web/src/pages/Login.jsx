import React, { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, setToken } from '../api.js'
import { Field } from '../components/Field.jsx'
import { Notice } from '../components/Feedback.jsx'

export default function Login() {
  const nav = useNavigate()
  const [mode, setMode] = useState('login')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState(null) // { text, error? }
  const [busy, setBusy] = useState(false)

  const submit = async (e) => {
    e.preventDefault()
    setErr(null)
    setBusy(true)
    try {
      const url = mode === 'login' ? '/api/auth/login' : '/api/auth/register'
      const data = await api.post(url, { username, password })
      setToken(data.token)
      nav('/')
    } catch (ex) {
      setErr({ text: ex.message, error: true })
    } finally {
      setBusy(false)
    }
  }

  const register = mode === 'register'
  return (
    <div className="auth-wrap">
      <div className="card auth-card">
        <p className="logo auth-brand"><span className="logo-tile" aria-hidden="true">L</span>LifeOS</p>
        <h1 className="page-title">{register ? '创建账户' : '登录'}</h1>
        <form className="auth-form" onSubmit={submit}>
          <Field label="用户名">
            <input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
          </Field>
          <Field label="密码" hint={register ? '至少 6 个字符' : undefined}>
            <input type="password" autoComplete={register ? 'new-password' : 'current-password'}
              minLength={register ? 6 : undefined} value={password}
              onChange={(e) => setPassword(e.target.value)} required />
          </Field>
          <Notice notice={err} />
          <button type="submit" disabled={busy}>{busy ? '正在提交…' : register ? '注册并登录' : '登录'}</button>
        </form>
        <button type="button" className="text-button auth-switch" onClick={() => {
          setErr(null)
          setMode(register ? 'login' : 'register')
        }}>{register ? '返回登录' : '注册新用户'}</button>
      </div>
    </div>
  )
}
