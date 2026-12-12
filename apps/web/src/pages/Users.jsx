import React, { useEffect, useState } from 'react'
import { api } from '../api.js'
import { Page } from '../components/Page.jsx'
import { ConfirmModal, MenuItem, MoreMenu } from '../components/Modal.jsx'
import { Loading, Notice } from '../components/Feedback.jsx'
import { formatDate } from '../lib/format.js'

export default function Users() {
  const [users, setUsers] = useState(null)
  const [me, setMe] = useState(null)
  const [notice, setNotice] = useState(null) // { text, error? }
  const [confirm, setConfirm] = useState(null) // { title, body, confirm, danger, action }

  const load = async () => {
    const meData = await api.get('/api/auth/me')
    setMe(meData)
    if (meData.is_admin) setUsers(await api.get('/api/auth/users'))
  }
  useEffect(() => { load().catch((ex) => setNotice({ text: ex.message, error: true })) }, [])

  const run = async (operation) => {
    try {
      await operation()
      await load()
      setNotice(null)
    } catch (ex) {
      setNotice({ text: ex.message, error: true })
    }
  }

  return (
    <Page title="用户管理" desc="查看本实例的账户，调整管理员权限或删除账户。">
      <Notice notice={notice} />
      {!users && !notice && <Loading label="正在加载用户…" />}

      {users && <div className="card">
          {users.map((u) => (
            <div className="list-item" key={u.id}>
              <div className="row list-copy">
                <b>{u.username}</b>
                {u.is_admin && <span className="badge primary">管理员</span>}
                {me && u.id === me.user_id && <span className="badge">当前登录</span>}
                <span className="muted">注册于 {u.created_at ? formatDate(u.created_at) : '—'}</span>
              </div>
              {u.id !== me?.user_id && (
                <div className="row">
                  <button type="button" className="text-button" onClick={() => setConfirm({
                    title: u.is_admin ? `收回「${u.username}」的管理员权限？` : `将「${u.username}」设为管理员？`,
                    confirm: u.is_admin ? '收回' : '授予',
                    action: () => api.put(`/api/auth/users/${u.id}/admin`, { is_admin: !u.is_admin }),
                  })}>{u.is_admin ? '收回管理员' : '设为管理员'}</button>
                  <MoreMenu label={`「${u.username}」的更多操作`}>
                    <MenuItem danger onClick={() => setConfirm({
                      title: `删除用户「${u.username}」及其全部数据？`,
                      body: '记录、目标、任务、待办、推演、小结和加密凭据都会被删除，此操作不可恢复。',
                      confirm: '删除', danger: true,
                      action: () => api.del(`/api/auth/users/${u.id}`),
                    })}>删除用户</MenuItem>
                  </MoreMenu>
                </div>
              )}
            </div>
          ))}
          {users.length === 0 && <p className="muted">暂无用户</p>}
        </div>}

      <ConfirmModal open={Boolean(confirm)} title={confirm?.title} body={confirm?.body}
        confirm={confirm?.confirm} danger={confirm?.danger}
        onConfirm={async () => { const action = confirm.action; setConfirm(null); await run(action) }}
        onCancel={() => setConfirm(null)} />
    </Page>
  )
}
