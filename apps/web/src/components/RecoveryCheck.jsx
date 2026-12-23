import React, { useState } from 'react'
import RestoreProgress from './RestoreProgress.jsx'
import { api } from '../api.js'

const status = {
  none: '还没有自动备份记录。',
  verified: '文件与上次恢复演练通过的版本一致。',
  failed: '上次备份或演练未通过，请联系管理员检查。',
  changed: '备份缺失或文件已变化，请保留可用副本并请管理员重新备份。',
}

export default function RecoveryCheck({ busy, setBusy }) {
  const [result, setResult] = useState(null)
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState('')
  async function check() {
    setBusy(true)
    setChecking(true)
    setError('')
    setResult(null)
    try {
      setResult(await api.post('/api/stats/recovery-check'))
    } catch (e) {
      setError(e.message)
    } finally {
      setChecking(false)
      setBusy(false)
    }
  }
  return <section className="panel-soft recovery-check" aria-label="本机数据健康与恢复">
    <div className="section-heading">
      <h3>本机数据健康与恢复</h3>
      <button type="button" disabled={busy} onClick={check}>{checking ? '正在演练恢复…' : '检查并生成恢复包'}</button>
    </div>
    <p className="muted">为当前账户创建副本，在临时库中恢复并核对数据关联、附件、笔记图片及成长值。通过后单独保存在本机，不覆盖自动备份。演练不会验证私密记录的 PIN。</p>
    {checking && <RestoreProgress />}
    {error && <p role="alert">{error}</p>}
    {result && <div className="form-stack" role="status">
      <small className="muted">检查时间 {result.at.replace('T', ' ')}</small>
      <p>自动备份 {result.automatic.day || ''} · {status[result.automatic.state]}</p>
      {result.ok ? <>
        <strong>当前账户恢复演练通过</strong>
        <p>{result.counts.entries} 条记录 · {result.counts.actions} 项待办 · {result.counts.goals} 个目标 · {result.counts.knowledge_notes} 篇笔记 · {result.files} 个文件</p>
        <div className="row">
          <a className="inline-link" download href={'/api/stats/backups/' + encodeURIComponent(result.file)}>下载已验证恢复包</a>
          <small className="muted">{Math.ceil(result.size / 1024)} KiB</small>
        </div>
        <p className="muted">要恢复时，登录没有业务数据的新账户，点「选择备份文件」，预览后确认恢复。私密记录仍需原 PIN。</p>
      </> : <p role="alert">未生成恢复包。{result.error}。请保留现有备份，检查附件和可用磁盘空间后重试。</p>}
    </div>}
  </section>
}
